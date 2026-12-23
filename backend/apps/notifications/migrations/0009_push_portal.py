"""One browser endpoint may now serve the learners' app and the admin portal (one row each). Existing rows of
administrator accounts were registered in the portal, so they are marked `admin`; everything else is `app`."""
from django.db import migrations, models


def mark_admin_rows(apps, schema_editor):
    Sub = apps.get_model("notifications", "PushSubscription")
    Sub.objects.filter(user__role="admin").update(portal="admin")


class Migration(migrations.Migration):

    dependencies = [("notifications", "0008_push_login_session")]

    operations = [
        migrations.AddField(model_name="pushsubscription", name="portal",
                            field=models.CharField(choices=[("app", "التطبيق"), ("admin", "لوحة الإدارة")], default="app", max_length=8)),
        migrations.AlterField(model_name="pushsubscription", name="endpoint", field=models.URLField(db_index=True, max_length=1000)),
        migrations.RunPython(mark_admin_rows, migrations.RunPython.noop),
        migrations.AddConstraint(model_name="pushsubscription",
                                 constraint=models.UniqueConstraint(fields=("endpoint", "portal"), name="push_endpoint_per_portal")),
    ]
