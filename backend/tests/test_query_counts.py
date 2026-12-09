"""M6 / M9: list and export endpoints whose query count must not grow with the number of rows."""
from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.models import TeacherAssignment
from apps.learning.models import Assignment, AssignmentStatus, ReviewSchedule
from apps.learning.reviews import _today

from .conftest import client_for, make_user

pytestmark = pytest.mark.django_db


def queries(fn):
    with CaptureQueriesContext(connection) as ctx:
        fn()
    return len(ctx.captured_queries)


# ---- M6: GET /assignments ----------------------------------------------------------------------------------------------
def schedule(teacher, student, *, due, open_task=False):
    src = Assignment.objects.create(student=student, teacher=teacher, kind="hifz", title="حفظ", surah=67, ayah_from=1, ayah_to=10,
                                    due_at=timezone.now(), status=AssignmentStatus.ACCEPTED)
    sch = ReviewSchedule.objects.create(student=student, teacher=teacher, source=src, surah=67, ayah_from=1, ayah_to=10, next_due=due)
    if open_task:
        Assignment.objects.create(student=student, teacher=teacher, kind="review", title="مراجعة", surah=67, ayah_from=1, ayah_to=10,
                                  due_at=timezone.now(), review_schedule=sch, review_cycle=1)
    return sch


def add_students(teacher, n, start):
    """Students with the usual mix: a review not due yet, and a due review whose task is already open."""
    for i in range(start, start + n):
        s = make_user(f"q{i}@x.test")
        TeacherAssignment.objects.create(teacher=teacher, student=s)
        schedule(teacher, s, due=_today(s) + timedelta(days=5))
        schedule(teacher, s, due=_today(s) - timedelta(days=1), open_task=True)


def test_assignment_list_queries_do_not_grow_with_students(world):
    c = client_for(world.t1)
    add_students(world.t1, 5, 0)
    c.get("/api/v1/assignments")
    small = queries(lambda: c.get("/api/v1/assignments"))
    add_students(world.t1, 25, 5)
    c.get("/api/v1/assignments")
    large = queries(lambda: c.get("/api/v1/assignments"))
    print(f"M6 queries: 6 students={small}, 31 students={large}")
    assert large == small, (small, large)        # before the fix: 30 -> 155 (about 5 per student)


@pytest.mark.parametrize("tz", ["Pacific/Kiritimati", "Pacific/Pago_Pago", "Africa/Cairo"])   # UTC+14, UTC-11
def test_due_reviews_are_still_generated_in_every_time_zone(world, tz):
    s = make_user(f"tz-{tz.split('/')[1].lower()}@x.test", timezone=tz)
    TeacherAssignment.objects.create(teacher=world.t1, student=s)
    due = schedule(world.t1, s, due=_today(s))
    later = schedule(world.t1, s, due=_today(s) + timedelta(days=1))
    client_for(world.t1).get("/api/v1/assignments")
    assert Assignment.objects.filter(review_schedule=due).count() == 1
    assert Assignment.objects.filter(review_schedule=later).count() == 0
