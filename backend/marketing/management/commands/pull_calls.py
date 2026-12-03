from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from dialer import views as dv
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
        r = records.pull_range(dv.get_client(), since, now)
        self.stdout.write(f"call records read: {r['read']}; unanswered Marketing calls kept: {r['kept']}")
        for start, why in r["failed"]:
            self.stdout.write(f"could not read the records from {timezone.localtime(start):%d %b %H:%M}: {why}")
        if r["failed"] and not r["read"]:
            raise CommandError("Could not read Smartflo's call records.")
