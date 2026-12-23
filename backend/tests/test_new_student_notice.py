"""A teacher is told when a student is put under their name, and asked to give a first session time (owner request,
23 Dec 2026). Every path that links a student to a teacher sends the same notice, once, with the student's name."""
import pytest

from apps.accounts.models import TeacherAssignment
from apps.accounts.reassign import assign_teacher
from apps.notifications.models import Notification
from apps.notifications.push import payload_for

from .conftest import client_for, make_user
from .test_student_import import post

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("commit_now")]


def teacher_notices(t):
    return list(Notification.objects.filter(recipient=t, kind="student_assigned"))


def test_admin_assignment_tells_the_teacher_by_name_to_give_a_time(world):
    s = make_user("new@x.test", full_name="عمر خالد", gender="male")
    assign_teacher(s, world.t1, world.admin, source="admin")
    (n,) = teacher_notices(world.t1)
    assert n.title == "طالب جديد سُجّل على اسمك"
    assert n.body == "سُجّل الطالب عمر خالد ضمن طلابك. حدّد له موعد الجلسة الأولى."
    assert n.data["student"] == s.pk                                     # a tap opens this student's page
    assign_teacher(s, world.t1, world.admin, source="admin")             # the same teacher again: nothing new
    assert len(teacher_notices(world.t1)) == 1


def test_wording_for_a_female_student(world):
    s = make_user("mona@x.test", full_name="منى سالم", gender="female")
    assign_teacher(s, world.t2, world.admin, source="admin")
    (n,) = teacher_notices(world.t2)
    assert n.title == "طالبة جديدة سُجّلت على اسمك" and n.body == "سُجّلت الطالبة منى سالم ضمن طلابك. حدّد لها موعد الجلسة الأولى."


def test_csv_import_tells_the_teacher_too(world):
    r = post(client_for(world.admin), f"أحمد علي,ahmed@x.test,,Africa/Cairo,,{world.t1.email},\n", dry=False)
    assert r.json()["result"]["created"] == 1
    (n,) = teacher_notices(world.t1)
    a = TeacherAssignment.objects.get(teacher=world.t1, student__email="ahmed@x.test")
    assert "أحمد علي" in n.body and "موعد الجلسة الأولى" in n.body and n.dedupe_key == f"assignment:{a.pk}:teacher"


def test_lock_screen_text_has_no_name():
    p = payload_for("student_assigned")
    assert "موعد" in p["body"] and "عمر" not in p["body"]
