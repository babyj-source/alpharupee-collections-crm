from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from dialer import accounts, callstats, views as dv
from marketing import records, services


class Command(BaseCommand):
    help = ("Reads Smartflo's call records and keeps the Marketing calls nobody answered (UnansweredCall), so Dials and the connect rate count every call "
            "the dialler placed. Customers who answered a dialler call that no agent took become Missed callback cases. It also keeps every outbound call of every Smartflo account "
            "without the customer's number (CallStat), for the MIS connectivity per caller ID. Prints counts only. `--days N` goes back N days (first run: 14 fills the 14-day chart).")

    def add_arguments(self, p):
        p.add_argument("--days", type=int, default=0)

    def handle(self, *a, **o):
        if not dv.enabled():
            raise CommandError("Smartflo is switched off on this server, or no token is set.")
        now = timezone.now()
        since = services.day_start(timezone.localtime(now - timedelta(days=max(1, o["days"]) - 1)).date()) if o["days"] else records.since_default(now)
        r = records.pull_range(dv.get_client(), since, now)
        self.stdout.write(f"call records read: {r['read']}; unanswered Marketing calls kept: {r['kept']}; "
                          f"new Missed callback cases (customer answered, no agent free): {r['cases']}; cases closed (spoken to since): {r['closed']}")
        for start, why in r["failed"]:
            self.stdout.write(f"could not read the records from {timezone.localtime(start):%d %b %H:%M}: {why}")
        self.stats(now, since if o["days"] else None)
        if r["failed"] and not r["read"]:
            raise CommandError("Could not read Smartflo's call records.")

    def stats(self, now, since):
        """Connectivity per caller ID: every outbound call of each Smartflo account. A failure here never stops the Marketing pull above."""
        for acct in accounts.available():
            if not dv.enabled(acct):
                continue
            try:
                n, failed = callstats.pull_range(dv.get_client(acct), since or callstats.since_default(acct, now), now)
                self.stdout.write(f"caller-ID stats, {accounts.label(acct)}: {n} outbound calls read" + (f"; {len(failed)} chunk(s) failed: {failed[0][1]}" if failed else ""))
            except Exception as exc:       # the stats must not break the pull
                self.stdout.write(f"caller-ID stats, {accounts.label(acct)}: could not read ({str(exc)[:120]})")
