from django.conf import settings
from django.db import models


class TimeStamped(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class AuditEvent(models.Model):
    """Append-only record of sensitive changes (who, what, on which object, when)."""

    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=64)
    target_type = models.CharField(max_length=64, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    data = models.JSONField(default=dict, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    request_id = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["target_type", "target_id"]), models.Index(fields=["action", "-created_at"])]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.action} {self.target_type}:{self.target_id}"


class AppSettings(models.Model):
    """Public, admin-editable platform settings (singleton row, pk=1). Secrets never live here."""

    org_name = models.CharField(max_length=120, default="الحلقة لتعليم القرآن")
    support_email = models.EmailField(default="halqa.app.eg@gmail.com")
    support_whatsapp = models.CharField(max_length=32, blank=True)
    show_support_button = models.BooleanField(default=False)
    default_timezone = models.CharField(max_length=64, default="Africa/Cairo")
    cancel_hours = models.PositiveSmallIntegerField(default=12)  # teachers' cancellations (students ask for an excuse)
    # A student may send «طلب اعتذار» until this many minutes before the session starts.
    excuse_deadline_minutes = models.PositiveSmallIntegerField(default=60)
    join_minutes = models.PositiveSmallIntegerField(default=10)
    individual_minutes = models.PositiveSmallIntegerField(default=45)
    group_minutes = models.PositiveSmallIntegerField(default=60)
    booking_horizon_days = models.PositiveSmallIntegerField(default=21)
    booking_lead_minutes = models.PositiveSmallIntegerField(default=60)
    # Teacher availability (24 h ranges): bookable starts every `slot_increment_minutes` (15 or 30) inside a window;
    # the session lengths a teacher may offer; the minimum gap kept between a teacher's sessions.
    slot_increment_minutes = models.PositiveSmallIntegerField(default=15)
    session_durations = models.JSONField(default=list, blank=True)  # [] = [30, 45, 60]
    session_buffer_minutes = models.PositiveSmallIntegerField(default=0)
    # Waiting list (PROMPT 44): how long an offered seat is held for the next student.
    waitlist_offer_hours = models.PositiveSmallIntegerField(default=12)
    # Make-up sessions for approved excuses: on/off, how long a credit lasts, who may grant one.
    makeup_enabled = models.BooleanField(default=True)
    makeup_expiry_days = models.PositiveSmallIntegerField(default=14)
    makeup_granters = models.CharField(max_length=16, default="teachers_admins")  # teachers_admins / admins
    open_signup = models.BooleanField(default=True)
    session_reminders = models.BooleanField(default=True)
    parent_weekly_report = models.BooleanField(default=True)
    # When the weekly parent report goes out (local time in default_timezone) and whether it is also emailed.
    parent_report_weekday = models.PositiveSmallIntegerField(default=4)  # Monday = 0 … Friday = 4
    parent_report_hour = models.PositiveSmallIntegerField(default=18)
    parent_report_email = models.BooleanField(default=False)
    # «اختر معلمك»: how often a student without a teacher gets the in-app reminder (hours; 0 = off).
    teacher_reminder_hours = models.PositiveSmallIntegerField(default=48)
    max_recording_seconds = models.PositiveSmallIntegerField(default=900)
    max_upload_mb = models.PositiveSmallIntegerField(default=25)
    # Spaced-repetition intervals in days (product defaults, not a pedagogical guarantee).
    review_intervals = models.JSONField(default=list, blank=True)
    # «نشاط المستخدمين» (owner request 3 Dec 2026): activity-log retention and the owner's report / digest times (Cairo).
    activity_retention_days = models.PositiveSmallIntegerField(default=365)
    owner_report_weekday = models.PositiveSmallIntegerField(default=4)   # Monday = 0 … Friday = 4
    owner_report_hour = models.PositiveSmallIntegerField(default=20)
    owner_digest_hour = models.PositiveSmallIntegerField(default=21)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    DEFAULT_REVIEW_INTERVALS = [1, 3, 7, 14, 30]

    @property
    def intervals(self) -> list[int]:
        return self.review_intervals or self.DEFAULT_REVIEW_INTERVALS

    @classmethod
    def load(cls) -> "AppSettings":
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class SavedView(TimeStamped):
    """An admin's named filter/sort preset for one admin list (the query only, never result data)."""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="saved_views")
    section = models.CharField(max_length=32)   # admin section, e.g. students, teachers, bookings
    name = models.CharField(max_length=60)
    query = models.CharField(max_length=1000)    # the list's URL query string (filters + sort)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["owner", "section", "name"], name="saved_view_unique_name")]


class ActivityEvent(models.Model):
    """A meaningful thing a person did in HALQA (owner request 3 Dec 2026; apps/core/activity.py). Recorded by the
    server where it happens (sign-in, the app in the foreground, a session joined, attendance, a recitation, feedback,
    a cancellation, a registration), never by background requests, polls, push or scheduled jobs. One row per
    (person, kind, Cairo day, reference): repeats the same day add nothing. Deleted after the retention period."""

    class Kind(models.TextChoices):
        LOGIN = "login", "تسجيل دخول"
        ACTIVE = "active", "استخدام التطبيق"
        REGISTERED = "registered", "إنشاء حساب"
        SESSION_JOINED = "session_joined", "دخول جلسة"
        SESSION_CANCELLED = "session_cancelled", "إلغاء جلسة"
        ATTENDANCE = "attendance", "تسجيل حضور"
        RECITATION = "recitation", "تسليم تلاوة"
        FEEDBACK = "feedback", "تقييم معلم"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="activity_events")
    kind = models.CharField(max_length=24, choices=Kind.choices)
    role = models.CharField(max_length=12)             # the role then (a promotion later does not rewrite history)
    day = models.DateField()                            # Africa/Cairo calendar day
    at = models.DateTimeField()
    ref = models.CharField(max_length=40, blank=True, default="")   # e.g. "occ:12", "booking:7" (never content)

    class Meta:
        db_table = "core_activity_event"
        constraints = [models.UniqueConstraint(fields=["user", "kind", "day", "ref"], name="activity_once_per_day")]
        indexes = [models.Index(fields=["day", "kind"]), models.Index(fields=["user", "at"]), models.Index(fields=["at"])]


class OwnerAlertPref(models.Model):
    """How one administrator wants each owner notice: immediately, in the daily or weekly digest, or not at all."""

    class Mode(models.TextChoices):
        IMMEDIATE = "immediate", "فوري"
        DAILY = "daily", "ملخص يومي"
        WEEKLY = "weekly", "ملخص أسبوعي"
        OFF = "off", "متوقف"

    admin = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="owner_alert_prefs")
    event = models.CharField(max_length=24)
    mode = models.CharField(max_length=10, choices=Mode.choices)

    class Meta:
        db_table = "core_owner_alert_pref"
        constraints = [models.UniqueConstraint(fields=["admin", "event"], name="owner_alert_once")]


class WeeklyReport(models.Model):
    """The owner's weekly activity report, once per week (Saturday–Friday, Cairo). The figures are stored as computed
    at delivery so the report does not change later; `week_start` is unique (never two reports for a week)."""

    week_start = models.DateField(unique=True)
    generated_at = models.DateTimeField(auto_now_add=True)
    data = models.JSONField(default=dict)

    class Meta:
        db_table = "core_weekly_report"
        ordering = ["-week_start"]
