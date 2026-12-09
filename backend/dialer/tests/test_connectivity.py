"""Connectivity per caller ID, worked out from the CRM's own records: the numbers configured in the CRM and the customers the CRM saw connect."""
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from dialer.models import Campaign, DialAttempt, DialerSession
from dialer.tests.test_dialer import ON, DialerBase


def attempt(s, n, cid, connected=False, minutes_ago=10, secs=0, account="main"):
    at = timezone.now() - timedelta(minutes=minutes_ago)
    return DialAttempt.objects.create(session=s, call_id=f"x-{n}", state="ended", started_at=at, caller_id=cid, account=account,
                                      connected_at=at + timedelta(seconds=5) if connected else None, ended_at=at + timedelta(seconds=5 + secs))


@ON
@override_settings(SMARTFLO_CALLER_ID="1600322818")
class StampTests(DialerBase):
    def test_a_call_is_stamped_with_the_campaigns_default_number(self):
        self.start()
        self.live()
        self.api(self.a1).get("/api/dialer/session")
        a = DialAttempt.objects.get()
        self.assertEqual((a.caller_id, a.account), ("1600322818", "main"))

    def test_a_number_chosen_on_the_campaign_wins(self):
        Campaign.objects.filter(key="dpd1_7").update(caller_id="+91 80658 82198")
        self.start()
        self.live()
        self.api(self.a1).get("/api/dialer/session")
        self.assertEqual(DialAttempt.objects.get().caller_id, "8065882198")


@ON
@override_settings(SMARTFLO_CALLER_ID="1600322818", SMARTFLO_ALT_API_TOKEN="alt-token", SMARTFLO_ALT_CALLER_ID="8065882198")
class ReportTests(DialerBase):
    def setUp(self):
        super().setUp()
        self.start()
        self.s = DialerSession.objects.get()
        self.mk = Campaign.objects.create(key="c_mk", label="Mkt Approved", custom=True, team="marketing", active=True)
        self.s_mk = DialerSession.objects.create(user=self.a2, campaign=self.mk, token_enc="x", token_expires_at=timezone.now() + timedelta(hours=1))
        # 1600: 10 dialled, 6 connected; 8065: 10 dialled, 2 connected; one Marketing call on 1600, connected
        for i in range(10):
            attempt(self.s, f"m{i}", "1600322818", connected=i < 6, minutes_ago=10 + i, secs=60 if i < 6 else 0)
        for i in range(10):
            attempt(self.s, f"a{i}", "8065882198", connected=i < 2, minutes_ago=10 + i, secs=30 if i < 2 else 0, account="alt")
        attempt(self.s_mk, "k1", "1600322818", connected=True, minutes_ago=3, secs=20)

    def get(self, user, q=""):
        return self.api(user).get(f"/api/mis/caller-ids{q}")

    def rows(self, q):
        r = self.get(self.head, q)
        self.assertEqual(r.status_code, 200, r.content)
        return {x["caller_id"]: x for x in r.json()["caller_ids"]}

    def test_each_caller_id_is_counted_on_its_own(self):
        rows = self.rows("?days=1&team=collections")
        a, b = rows["1600322818"], rows["8065882198"]
        self.assertEqual((a["dialled"], a["connected"], a["connect_rate"], a["avg_talk_seconds"]), (10, 6, 60.0, 60))
        self.assertEqual((b["dialled"], b["connected"], b["connect_rate"], b["avg_talk_seconds"]), (10, 2, 20.0, 30))
        self.assertEqual((a["account"], b["account"], b["account_label"]), ("main", "alt", "8065882198 account"))
        self.assertTrue(a["configured"] and b["configured"])

    def test_team_filter_and_both(self):
        self.assertEqual(self.rows("?days=1&team=")["1600322818"]["dialled"], 11)
        mk = self.rows("?days=1&team=marketing")["1600322818"]
        self.assertEqual((mk["dialled"], mk["connected"], mk["connect_rate"]), (1, 1, 100.0))

    def test_a_configured_number_with_no_calls_is_still_listed(self):
        DialAttempt.objects.filter(caller_id="8065882198").delete()
        b = self.rows("?days=1&team=collections")["8065882198"]
        self.assertEqual((b["dialled"], b["connected"], b["connect_rate"], b["configured"]), (0, 0, None, True))

    def test_a_number_set_on_a_campaign_is_listed_with_that_campaign(self):
        Campaign.objects.filter(key="dpd1_7").update(caller_id="9000000001", active=True)
        c = self.rows("?days=1&team=collections")["9000000001"]
        self.assertEqual((c["dialled"], c["configured"], c["used_by"]), (0, True, ["1-7 DPD"]))
        self.assertNotIn("1-7 DPD", self.rows("?days=1&team=collections")["1600322818"]["used_by"])

    def test_a_number_no_longer_configured_still_shows_its_history(self):
        attempt(self.s, "gone", "7000000000", connected=True)
        r = self.rows("?days=1&team=collections")["7000000000"]
        self.assertEqual((r["dialled"], r["configured"]), (1, False))

    def test_calls_from_before_the_number_was_kept_count_for_the_main_number(self):
        attempt(self.s, "old", "", connected=True)
        self.assertEqual(self.rows("?days=1&team=collections")["1600322818"]["dialled"], 11)

    def test_by_campaign_and_per_day(self):
        r = self.get(self.head, "?days=7&team=collections").json()
        self.assertEqual({(x["caller_id"], x["campaign"]) for x in r["by_campaign"]}, {("1600322818", "1-7 DPD"), ("8065882198", "1-7 DPD")})
        today = r["daily"][-1]
        self.assertEqual(today["date"], str(timezone.localdate()))
        self.assertEqual(today["by_caller_id"]["8065882198"], {"dialled": 10, "connected": 2, "connect_rate": 20.0})
        self.assertEqual(len(r["daily"]), 7)
        self.assertTrue(r["as_of"])

    def test_old_calls_fall_outside_a_short_period(self):
        attempt(self.s, "ancient", "1600322818", connected=True, minutes_ago=10 * 24 * 60)
        self.assertEqual(self.rows("?days=7&team=collections")["1600322818"]["dialled"], 10)
        self.assertEqual(self.rows("?days=30&team=collections")["1600322818"]["dialled"], 11)

    def test_only_a_head_can_see_it(self):
        self.assertEqual(self.get(self.a1).status_code, 403)

    def test_nothing_is_downloaded_from_smartflo(self):
        from dialer import views
        with mock.patch.object(views, "get_client", side_effect=AssertionError("the MIS must not call Smartflo")):
            self.assertEqual(self.get(self.head, "?days=1").status_code, 200)
