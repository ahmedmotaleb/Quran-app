# An administrator with the «مسؤول الجلسات» preset (no «عرض نشاط المستخدمين»): ops@halqa.app / halqa123.
from apps.accounts import admin_access as aa
from apps.accounts.models import AdminProfile, Role, User

u = User.objects.filter(email="ops@halqa.app").first() or User.objects.create_user("ops@halqa.app", "halqa123", full_name="مسؤول الجلسات", role=Role.ADMIN, is_staff=True)
AdminProfile.objects.update_or_create(user=u, defaults={"access_level": "admin", "preset": "sessions", "permissions": sorted(aa.PRESETS["sessions"])})
