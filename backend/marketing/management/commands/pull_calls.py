from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from dialer import views as dv
from dialer.smartflo import SmartfloError
from marketing import records, services


class Command(BaseCommand):
    help = ("Reads Smartflo's call records and keeps the Marketing calls nobody answered (UnansweredCall), so Dials and the connect rate count every call "
            "the dialler placed. Prints counts only. `--days N` goes back N days (first run: 14 fills the 14-day chart).")

    def add_arguments(self, p):
        p.add_argument("--days", type=int, default=0)

    def handle(self, *a, **o):
        if not dv.enabled():
            raise CommandError("Smartflo is switched off on this server, or no token is set.")
        now = timezone.now()
        since = services.day_start(timezone.localtime(now - timedelta(days=max(1, o["days"]) - 1)).date()) if o["days"] else records.since_default(now)
        try:
            r = records.pull(dv.get_client(), since, now)
        except SmartfloError as exc:
            raise CommandError(f"Could not read Smartflo's call records: {str(exc)[:200]}")
        self.stdout.write(f"call records read: {r['read']}; unanswered Marketing calls kept: {r['kept']}")
