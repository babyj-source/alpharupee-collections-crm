from django.core.management.base import BaseCommand, CommandError

from marketing import los


class Command(BaseCommand):
    help = ("Reads the LOS (read-only MongoDB) and keeps the Marketing lists (LosLead) in line with it: applications last touched within "
            "LOS_RECENT_DAYS and at least LOS_WAIT_MINUTES ago, stopped at a step, not holding an active loan. Prints counts only. "
            "`--dry-run` changes nothing.")

    def add_arguments(self, p):
        p.add_argument("--dry-run", action="store_true")

    def handle(self, *a, **o):
        try:
            r = los.sync(dry_run=o["dry_run"])
        except Exception as exc:
            raise CommandError(f"Could not read the LOS: {type(exc).__name__}: {str(exc)[:200]}")
        out = self.stdout.write
        out(("DRY RUN, nothing saved. " if o["dry_run"] else "") + f"applications in the window: {r['scanned']}")
        for camp in ("approved", "application"):
            rows = sorted((k, n) for k, n in r["eligible"].items() if k[0] == camp)
            out(f"\ncampaign {camp}: {sum(n for _k, n in rows)} customer(s)")
            for (_c, reason), n in rows:
                out(f"   {los.REASONS[reason]}: {n}")
        out("\nnot called: " + (", ".join(f"{k} {n}" for k, n in sorted(r["skipped"].items())) or "none"))
        out(f"left the list since the last run: {r['left']}")
