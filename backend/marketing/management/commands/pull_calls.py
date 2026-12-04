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
        p.add_argument("--inbound-report", action="store_true", help="only print which IVR / queue names the last 7 days of inbound calls went through, "
                                                                  "to set MARKETING_SALES_MATCH; changes nothing")

    def handle(self, *a, **o):
        if not dv.enabled():
            raise CommandError("Smartflo is switched off on this server, or no token is set.")
        now = timezone.now()
        if o["inbound_report"]:
            return self.report(now)
        since = services.day_start(timezone.localtime(now - timedelta(days=max(1, o["days"]) - 1)).date()) if o["days"] else records.since_default(now)
        client = dv.get_client()
        r = records.pull_range(client, since, now)
        self.stdout.write(f"call records read: {r['read']}; unanswered Marketing calls kept: {r['kept']}")
        for start, why in r["failed"]:
            self.stdout.write(f"could not read the records from {timezone.localtime(start):%d %b %H:%M}: {why}")
        m = records.pull_missed(client, min(since, now - timedelta(days=1)), now)       # inbound: missed sales calls become Missed callback cases
        self.stdout.write(f"inbound calls read: {m['read']}; through the sales option: {m['sales']}; new missed-callback cases: {m['new']}; closed: {m['closed']}")
        for start, why in m["failed"]:
            self.stdout.write(f"could not read the inbound records from {timezone.localtime(start):%d %b %H:%M}: {why}")
        if r["failed"] and not r["read"]:
            raise CommandError("Could not read Smartflo's call records.")

    def report(self, now):
        from collections import Counter

        client = dv.get_client()
        names, status, dids, keys, talked = Counter(), Counter(), Counter(), Counter(), 0
        for day in range(7):
            end = now - timedelta(days=day)
            payload = client.call_records(timezone.localtime(end - timedelta(days=1)).strftime(records.FMT), timezone.localtime(end).strftime(records.FMT),
                                          page=1, limit=records.PAGE, direction="inbound")
            for it in (payload.get("results") if isinstance(payload, dict) else payload) or []:
                flow = [str(f.get("name") or f.get("type")) for f in (it.get("call_flow") or []) if isinstance(f, dict) and f.get("type") not in ("init", "hangup")]
                names[(str(it.get("service") or ""), str(it.get("department_name") or ""), " > ".join(flow))] += 1
                status[str(it.get("status"))] += 1
                dids["…" + records._digits(it.get("did_number"))[-4:]] += 1          # the number the customer dialled, last 4 digits only
                keys[str(it.get("dtmf_input") or "-")] += 1                         # the key pressed on the IVR menu
                talked += 1 if (it.get("answered_seconds") or 0) > 0 else 0
        self.stdout.write(f"inbound calls by status: {dict(status)}")
        self.stdout.write(f"calls with talk time: {talked}")
        self.stdout.write(f"number dialled: {dict(dids.most_common(10))}")
        self.stdout.write(f"key pressed: {dict(keys.most_common(12))}")
        self.stdout.write(f"sales words now: {records.sales_words()}")
        for (service, dept, flow), n in names.most_common(25):
            self.stdout.write(f"{n:4d}  service={service!r}  department={dept!r}  flow={flow!r}")
