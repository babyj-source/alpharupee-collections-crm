"""Connectivity per caller ID: outbound call records are kept without the customer's number and added up per number in the MIS."""
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from dialer import callstats
from dialer import views as dv
from dialer.models import CallStat
from dialer.tests.test_dialer import ON, DialerBase


def record(n, did="+911600322818", status="answered", campaign="CRM 1 7 DPD asha 5", picked=None, secs=30, at=None):
    at = timezone.localtime(at or timezone.now() - timedelta(minutes=5))
    flow = [{"type": "init"}, {"type": "Dialer"}]
    if picked or status == "answered":
        flow.append({"type": "Customer", "dialst": "Answered"})
    return {"call_id": f"c-{n}", "direction": "outbound", "status": status, "date": at.strftime("%Y-%m-%d"), "time": at.strftime("%H:%M:%S"),
            "answered_seconds": secs if status == "answered" else 0, "call_duration": secs, "client_number": "XXXXXX0065", "did_number": did,
            "dialer_call_details": {"campaign_name": campaign}, "call_flow": flow}


class FakeRecords:
    def __init__(self, results, account="main"):
        self.results, self.account, self.asked = results, account, []

    def call_records(self, from_date, to_date, page=1, limit=50, call_id=None, call_type=None, direction=None):
        self.asked.append((from_date, to_date, page, direction))
        return {"count": len(self.results), "limit": limit, "page": page, "results": self.results if page == 1 else []}


class ParseAndPullTests(DialerBase):
    def test_parse_keeps_the_caller_id_the_team_and_whether_the_customer_picked_up(self):
        calls = [record(1), record(2, status="missed"), record(3, status="missed", picked=True, campaign="CRM Mkt Approved"), {"call_id": "x"}]
        count, rows = callstats.parse({"count": 4, "results": calls}, "alt")
        self.assertEqual((count, len(rows)), (4, 3))                    # the last record has no caller ID or time
        by = {r["call_id"]: r for r in rows}
        self.assertEqual((by["c-1"]["caller_id"], by["c-1"]["account"], by["c-1"]["team"], by["c-1"]["customer_picked"], by["c-1"]["agent_answered"]),
                         ("1600322818", "alt", "collections", True, True))
        self.assertEqual((by["c-2"]["customer_picked"], by["c-2"]["agent_answered"]), (False, False))
        self.assertEqual((by["c-3"]["team"], by["c-3"]["customer_picked"], by["c-3"]["agent_answered"]), ("marketing", True, False))   # picked up, no agent free
        self.assertNotIn("number", by["c-1"])                             # the customer's number is never kept

    def test_pull_is_safe_to_repeat(self):
        client = FakeRecords([record(1), record(2, status="missed")])
        since = timezone.now() - timedelta(hours=1)
        self.assertEqual(callstats.pull(client, since), 2)
        callstats.pull(client, since)
        self.assertEqual(CallStat.objects.count(), 2)
        self.assertEqual(client.asked[0][3], "outbound")

    def test_since_default_starts_a_little_before_the_newest_call_we_hold(self):
        CallStat.objects.create(call_id="a", account="alt", caller_id="8065882198", at=timezone.now() - timedelta(hours=1))
        newest = CallStat.objects.get(call_id="a").at
        self.assertEqual(callstats.since_default("alt"), newest - timedelta(minutes=30))
        self.assertLess(callstats.since_default("main"), timezone.now())     # nothing held for main: the start of today


@ON
@override_settings(SMARTFLO_ALT_API_TOKEN="alt-token", SMARTFLO_ALT_CALLER_ID="8065882198", SMARTFLO_CALLER_ID="1600322818")
class ReportTests(DialerBase):
    def setUp(self):
        super().setUp()
        n = 0
        # 1600: 10 dialled, 6 picked up (5 taken by an agent, 1 dropped); 8065: 10 dialled, 2 picked up; one Marketing call on 1600
        for i in range(10):
            n += 1
            CallStat.objects.create(call_id=f"m{n}", account="main", caller_id="1600322818", campaign_name="CRM 1 7 DPD asha 5", at=timezone.now() - timedelta(minutes=10 + i),
                                    customer_picked=i < 6, agent_answered=i < 5, talk_seconds=60 if i < 5 else 0)
        for i in range(10):
            n += 1
            CallStat.objects.create(call_id=f"a{n}", account="alt", caller_id="8065882198", campaign_name="CRM 8 15 DPD asha 7", at=timezone.now() - timedelta(minutes=10 + i),
                                    customer_picked=i < 2, agent_answered=i < 2, talk_seconds=30 if i < 2 else 0)
        CallStat.objects.create(call_id="mk1", account="main", caller_id="1600322818", team="marketing", campaign_name="CRM Mkt Approved", at=timezone.now() - timedelta(minutes=3),
                                customer_picked=True, agent_answered=False)

    def get(self, user, q=""):
        return self.api(user).get(f"/api/mis/caller-ids{q}")

    def test_each_caller_id_is_counted_on_its_own(self):
        r = self.get(self.head, "?days=1&team=collections")
        self.assertEqual(r.status_code, 200, r.content)
        rows = {x["caller_id"]: x for x in r.json()["caller_ids"]}
        self.assertEqual((rows["1600322818"]["dialled"], rows["1600322818"]["picked"], rows["1600322818"]["connect_rate"]), (10, 6, 60.0))
        self.assertEqual((rows["8065882198"]["dialled"], rows["8065882198"]["picked"], rows["8065882198"]["connect_rate"]), (10, 2, 20.0))
        self.assertEqual((rows["1600322818"]["agent_answered"], rows["1600322818"]["avg_talk_seconds"]), (5, 60))
        self.assertEqual(rows["8065882198"]["account_label"], "8065882198 account")

    def test_team_filter_and_both(self):
        both = {x["caller_id"]: x for x in self.get(self.head, "?days=1&team=").json()["caller_ids"]}
        self.assertEqual(both["1600322818"]["dialled"], 11)
        mk = self.get(self.head, "?days=1&team=marketing").json()["caller_ids"]
        self.assertEqual([(x["caller_id"], x["dialled"], x["picked"], x["agent_answered"]) for x in mk], [("1600322818", 1, 1, 0)])   # picked up, no agent took it

    def test_by_campaign_and_per_day(self):
        r = self.get(self.head, "?days=7&team=collections").json()
        self.assertEqual({(x["caller_id"], x["campaign"]) for x in r["by_campaign"]},
                         {("1600322818", "CRM 1 7 DPD asha 5"), ("8065882198", "CRM 8 15 DPD asha 7")})
        today = r["daily"][-1]
        self.assertEqual(today["date"], str(timezone.localdate()))
        self.assertEqual(today["by_caller_id"]["8065882198"], {"dialled": 10, "picked": 2, "connect_rate": 20.0})
        self.assertEqual(len(r["daily"]), 7)
        self.assertTrue(r["as_of"])

    def test_old_calls_fall_outside_a_short_period(self):
        CallStat.objects.create(call_id="old", account="main", caller_id="1600322818", at=timezone.now() - timedelta(days=10), customer_picked=True)
        n = {x["caller_id"]: x["dialled"] for x in self.get(self.head, "?days=7&team=collections").json()["caller_ids"]}["1600322818"]
        self.assertEqual(n, 10)
        n30 = {x["caller_id"]: x["dialled"] for x in self.get(self.head, "?days=30&team=collections").json()["caller_ids"]}["1600322818"]
        self.assertEqual(n30, 11)

    def test_only_a_head_can_see_it(self):
        self.assertEqual(self.get(self.a1).status_code, 403)

    def test_pull_calls_reads_every_account_and_keeps_going_if_one_fails(self):
        class Boom(FakeRecords):
            def call_records(self, *a, **k):
                from dialer.smartflo import SmartfloError
                raise SmartfloError("down")
        clients = {"main": FakeRecords([record(901, did="+911600322818")], "main"), "alt": Boom([], "alt")}
        out = StringIO()
        with mock.patch.object(dv, "get_client", side_effect=lambda account="main": clients[account]):
            call_command("pull_calls", stdout=out)
        text = out.getvalue()
        self.assertIn("caller-ID stats, 1600322818 account: 1 outbound calls read", text)
        self.assertIn("caller-ID stats, 8065882198 account:", text)
        self.assertIn("failed", text)
        self.assertTrue(CallStat.objects.filter(call_id="c-901", account="main").exists())
