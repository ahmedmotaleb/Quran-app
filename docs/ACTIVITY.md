# «الحلقات» and «نشاط المستخدمين» (3 Dec 2026)

## One «الحلقات» page (admin portal)
The menu entries «الحلقات», «المحاضرات» and «الجلسات والحجوزات» are now one entry, «الحلقات», with these tabs:

| Tab | Contents | Needs |
| --- | --- | --- |
| نظرة عامة | this week's counts, sessions running now, today's sessions, upcoming ones | `sessions.view` |
| الحلقات | group circles · weekly sessions (series) · lectures | `circles.view` / `sessions.view` / `courses.view` |
| الجدول | the Saturday–Friday week: each session's teacher, students, attendance, excuse status and result. Admins can create a session (any active students), change its time, length, title or link, manage participants, or cancel it | `sessions.view`; changes need `sessions.manage` |
| الحجوزات | all bookings (cancellations with their reasons) · excuse requests | `bookings.view` / `excuses.review` |
| السجل | scheduling changes from the audit log. Excuse reasons are never shown here | `sessions.view` |

- **Old addresses keep working:** `#/admin/bookings` and `#/admin/lectures` open the matching tab.
- **No data moved:** the server tables and permissions are unchanged.
- **Times:** shown in the device's time zone, 24-hour. Weeks are academy weeks (Cairo).

## «نشاط المستخدمين»
- **Who can see it:** owners, and admins given «عرض نشاط المستخدمين» (`activity.view`). No preset includes it. The CSV
  export also needs `exports.create`. The server enforces both.
- **What is recorded (server side only, `core_activity_event`):**
  - sign-in (every method);
  - registration;
  - app use: the app opens or returns to the foreground, at most every 5 minutes;
  - joining a session (a student, or a teacher from HALQA);
  - attendance recorded by a teacher;
  - a recitation submitted;
  - teacher feedback;
  - a session cancelled.
- **What is not recorded:**
  - background polls, push deliveries and scheduled jobs;
  - administrators.
- **No duplicates:** one row per person, kind, Cairo day and reference. Nothing private is stored: no content,
  recordings or tokens.
- **Retention:** deleted after «مدة الاحتفاظ بسجل النشاط» (365 days by default; 30–1825).
- **Session figures are read from the scheduling tables:**
  - «انعقدت» only when at least one participant is marked present or late. **An ended session is never counted as
    held because its time passed.**
  - «بلا تأكيد»: ended with no attendance recorded.
  - «بدأت»: someone joined from HALQA, or attendance exists.
  - **Teaching hours are an estimate** (the scheduled length of held sessions). HALQA cannot measure time inside
    Meet or Zoom.

## Owner notices (existing inbox and Web Push)
Each administrator with `activity.view` chooses, per event: فوري / ملخص يومي / ملخص أسبوعي / متوقف.

| Event | Default |
| --- | --- |
| تسجيل مستخدم جديد | فوري |
| أول نشاط للمستخدم في اليوم | متوقف |
| بدء جلسة | متوقف |
| انعقاد جلسة | متوقف |
| إلغاء جلسة | ملخص يومي |
| جلسة انتهت دون حضور مسجَّل للمعلم | فوري |
| غياب طالب | ملخص يومي |
| التقرير الأسبوعي | فوري |

- **Lock screen:** a phone shows only «تحديث جديد على نشاط الحلقة.». A tap opens «نشاط المستخدمين».
- **No duplicates:** every notice has a dedupe key. The daily digest is sent once per day, and the weekly report once
  per week (`core_weekly_report.week_start` is unique).

## Weekly report
- **When:** default Friday 20:00 Africa/Cairo, configurable in «الإعدادات». It follows daylight saving time.
- **Coverage:** the 7 Cairo days ending on the report day.
- **Contents:**
  - active users, teachers and students;
  - new users;
  - sessions scheduled, held, cancelled and missed;
  - estimated hours and the attendance rate;
  - change from the previous week;
  - a per-teacher table.
- **Storage:** stored as sent, and listed under «التقارير الأسبوعية».
- **Schedule:** the hourly job (`run_scheduled` → `owner_activity`) sends it once its time has come. It is never more
  than 2 days late, so an old report is not sent after downtime.
- **Testing:** `python manage.py owner_activity --force-report` sends it now.

## Not verified
**Web Push delivery of these notices on a real phone has not been tested.** Check on a real Android and iPhone that
a «تسجيل مستخدم جديد» notice arrives and opens the page before relying on it.
