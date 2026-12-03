"""Hourly (run_scheduled): owner notices about session outcomes, the daily digest, the weekly report, and deleting
activity records older than the retention setting. Every step is idempotent (dedupe keys, unique report week).
`--force-report` / `--force-digest` deliver now regardless of the configured time (owner/ops testing)."""
from django.core.management.base import BaseCommand

from apps.core import activity, owner_alerts


class Command(BaseCommand):
    help = "Owner activity notices, digests, weekly report and retention."

    def add_arguments(self, parser):
        parser.add_argument("--force-report", action="store_true")
        parser.add_argument("--force-digest", action="store_true")

    def handle(self, force_report=False, force_digest=False, **_):
        n = owner_alerts.session_outcomes()
        d = owner_alerts.daily_digest(force=force_digest)
        r = owner_alerts.weekly_report(force=force_report)
        p = activity.purge_old()
        self.stdout.write(f"owner_activity: {n} session notices, {d} digests, report {'sent ' + str(r.week_start) if r else 'not due'}, {p} old events removed")
