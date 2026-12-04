"""The three campaigns added to Marketing: Missed callback (sales), Repeat (closed loan) and Call back."""
from datetime import date, datetime, timedelta
from unittest import mock

from django.utils import timezone

from dialer.models import Campaign
from marketing import records, repeat, services
from marketing.models import AgentCampaign, LeadPush, LosLead, MarketingCall, UnansweredCall

from .test_marketing import MarketingBase


def inbound(call_id, status, number, when, service="IVR: Main IVR Sales"):
    return {"call_id": call_id, "date": timezone.localtime(when).strftime("%Y-%m-%d"), "time": timezone.localtime(when).strftime("%H:%M:%S"),
            "status": status, "direction": "inbound", "client_number": "+91" + number, "service": service, "description": "Call received",
            "call_flow": [{"type": "IVR", "name": "Main IVR"}], "dialer_call_details": {}}


class MissedCallbackTests(MarketingBase):
    def pull(self, recs, now=None):
        client = mock.Mock()
        client.call_records.return_value = {"count": len(recs), "results": recs}
        now = now or timezone.now()
        return records.pull_missed(client, now - timedelta(hours=3), now)

    def test_a_missed_sales_call_becomes_a_case_and_other_calls_do_not(self):
        now = timezone.now()
        out = self.pull([inbound("m1", "missed", "9810000001", now - timedelta(minutes=20)),
                         inbound("m2", "missed", "9810000002", now - timedelta(minutes=10), service="IVR: Main IVR CX Support"),
                         inbound("m3", "answered", "9810000003", now - timedelta(minutes=5))], now)
        self.assertEqual((out["read"], out["sales"], out["new"]), (3, 2, 1))
        lead = LosLead.objects.get(campaign="missed")
        self.assertEqual((lead.mobile, lead.reason, lead.in_pool), ("919810000001", "missed", True))
        self.assertLess(abs(lead.last_activity - (now - timedelta(minutes=20))), timedelta(seconds=1))

    def test_running_it_again_or_missing_twice_does_not_start_another_case(self):
        now = timezone.now()
        recs = [inbound("m1", "missed", "9810000001", now - timedelta(minutes=50)), inbound("m2", "missed", "9810000001", now - timedelta(minutes=20))]
        self.pull(recs, now)
        self.pull(recs, now)
        self.assertEqual(LosLead.objects.filter(campaign="missed").count(), 1)

    def test_a_customer_who_got_through_later_closes_the_case_and_stays_closed(self):
        now = timezone.now()
        recs = [inbound("m1", "missed", "9810000001", now - timedelta(minutes=50)), inbound("a1", "answered", "9810000001", now - timedelta(minutes=20))]
        out = self.pull(recs, now)
        self.assertEqual(out["closed"], 1)
        self.assertFalse(LosLead.objects.get(campaign="missed").in_pool)
        self.pull(recs, now)
        self.assertFalse(LosLead.objects.get(campaign="missed").in_pool)
        self.assertEqual(LosLead.objects.filter(campaign="missed").count(), 1)

    def test_a_customer_with_an_active_loan_is_not_a_marketing_case(self):
        from loans.models import Loan
        self.assertTrue(Loan.objects.exists())
        loan = Loan.objects.first()
        Loan.objects.filter(pk=loan.pk).update(borrower_mobile="9810000009", operational_status="0")
        self.pull([inbound("m1", "missed", "9810000009", timezone.now() - timedelta(minutes=5))])
        self.assertFalse(LosLead.objects.filter(campaign="missed").exists())

    def test_the_name_comes_from_an_application_the_customer_made(self):
        self.lead("A9", "approved", "offer", "9810000044", "Zoya Khan", timezone.now() - timedelta(hours=1))
        self.pull([inbound("m1", "missed", "9810000044", timezone.now() - timedelta(minutes=5))])
        self.assertEqual(LosLead.objects.get(campaign="missed").name, "Zoya Khan")

    def test_call_plan_at_once_then_two_hours_then_day_three_from_ten(self):
        now = timezone.now()
        lead = self.lead("MC1", "missed", "missed", "9810000001", "", now - timedelta(minutes=10))
        self.assertEqual([l.pk for l in services.pool("missed", now)], [lead.pk])           # at once
        UnansweredCall.objects.create(call_id="u1", campaign="missed", lead=lead, status="missed", at=now)
        self.assertEqual(services.pool("missed", now + timedelta(hours=1)).count(), 0)       # too soon
        self.assertEqual(services.pool("missed", now + timedelta(hours=2, minutes=1)).count(), 1)
        UnansweredCall.objects.create(call_id="u2", campaign="missed", lead=lead, status="missed", at=now + timedelta(hours=2, minutes=5))
        self.assertEqual(services.pool("missed", now + timedelta(hours=5)).count(), 0)       # waits for day 3
        day3 = timezone.localtime(now).replace(hour=9, minute=0) + timedelta(days=2)
        self.assertEqual(services.pool("missed", day3).count(), 0)                           # not before 10:00
        self.assertEqual(services.pool("missed", day3.replace(hour=10, minute=5)).count(), 1)
        UnansweredCall.objects.create(call_id="u3", campaign="missed", lead=lead, status="missed", at=day3.replace(hour=10, minute=6))
        self.assertEqual(services.pool("missed", day3.replace(hour=15)).count(), 0)         # three calls: the case is over

    def test_oldest_miss_first_and_a_customer_who_was_dealt_with_drops_out(self):
        now = timezone.now()
        a = self.lead("MC1", "missed", "missed", "9810000001", "", now - timedelta(minutes=5))
        b = self.lead("MC2", "missed", "missed", "9810000002", "", now - timedelta(minutes=25))
        self.assertEqual([l.pk for l in services.pool("missed", now)], [b.pk, a.pk])
        MarketingCall.objects.create(agent=self.m1, lead=b, outcome="not_interested", called_at=now)
        self.assertEqual([l.pk for l in services.pool("missed", now)], [a.pk])

    def test_the_los_sync_leaves_missed_and_repeat_cases_alone(self):
        from marketing import los
        mk = self.lead("MC1", "missed", "missed", "9810000001", "", timezone.now())
        rp = self.lead("RP1", "repeat", "repeat", "9810000002", "", timezone.now())
        db = mock.MagicMock()
        db["entity_data"].find.return_value = []
        los.sync(db=db)
        mk.refresh_from_db(); rp.refresh_from_db()
        self.assertTrue(mk.in_pool and rp.in_pool)
        self.assertFalse(LosLead.objects.get(pk=self.ap1.pk).in_pool)       # the LOS campaigns still follow the LOS


class FakeLms:
    def __init__(self, closed, active=(), phones=None):
        self._closed, self._active, self._phones = closed, list(active), phones or {}

    def closed_since(self, since):
        return [r for r in self._closed if r["closed_on_value_date"] >= since]

    def active_customer_ids(self):
        return self._active

    def phones(self, ids):
        return {str(i): self._phones[str(i)] for i in ids if str(i) in self._phones}


class RepeatTests(MarketingBase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()

    def acct(self, n, cid, days_ago, first="Neha", last="Shah"):
        return {"account_id": n, "customer_id": cid, "holder_num": 1, "first_name": first, "middle_name": "", "last_name": last,
                "closed_on_value_date": self.today - timedelta(days=days_ago)}

    def test_closed_loans_of_customers_with_no_active_loan_become_repeat_cases(self):
        lms = FakeLms([self.acct("L1", 1, 1), self.acct("L2", 2, 2), self.acct("L3", 3, 1), self.acct("L4", 4, 1)], active=[3],
                      phones={"1": ("9820000001", None), "2": ("0", "9820000002"), "3": ("9820000003", None), "4": ("12", None)})
        out = repeat.sync(lms)
        self.assertEqual((out["closed"], out["eligible"]), (4, 2))
        self.assertEqual(out["skipped"], {"active_loan": 1, "no_mobile": 1})
        lead = LosLead.objects.get(application_id="RPL1")
        self.assertEqual((lead.campaign, lead.mobile, lead.name, lead.stage), ("repeat", "919820000001", "Neha Shah", "CLOSED"))
        self.assertEqual(LosLead.objects.get(application_id="RPL2").mobile, "919820000002")

    def test_a_customer_who_took_a_new_loan_or_aged_out_leaves_the_list(self):
        lms = FakeLms([self.acct("L1", 1, 1)], phones={"1": ("9820000001", None)})
        repeat.sync(lms)
        out = repeat.sync(FakeLms([self.acct("L1", 1, 1)], active=[1], phones={"1": ("9820000001", None)}))
        self.assertEqual(out["left"], 1)
        self.assertFalse(LosLead.objects.get(application_id="RPL1").in_pool)

    def test_the_latest_closure_counts_when_a_customer_has_several(self):
        lms = FakeLms([self.acct("L1", 1, 5), self.acct("L9", 1, 1)], phones={"1": ("9820000001", None)})
        out = repeat.sync(lms)
        self.assertEqual(out["eligible"], 1)
        self.assertTrue(LosLead.objects.filter(application_id="RPL9").exists())

    def test_the_customer_is_rung_on_day_two_and_day_five_only(self):
        lms = FakeLms([self.acct("D1", 1, 0), self.acct("D2", 2, 1), self.acct("D3", 3, 2), self.acct("D5", 4, 4), self.acct("D6", 5, 5)],
                      phones={str(i): (f"982000000{i}", None) for i in range(1, 6)})
        repeat.sync(lms)
        ids = sorted(l.application_id for l in services.pool("repeat"))
        self.assertEqual(ids, ["RPD2", "RPD5"])

    def test_three_calls_a_day_then_no_more_and_a_talk_ends_the_day(self):
        repeat.sync(FakeLms([self.acct("D2", 2, 1)], phones={"2": ("9820000002", None)}))
        lead = LosLead.objects.get(application_id="RPD2")
        now = timezone.now()
        for i in range(3):
            UnansweredCall.objects.create(call_id=f"r{i}", campaign="repeat", lead=lead, status="missed", at=now - timedelta(minutes=10 * i))
        self.assertEqual(services.pool("repeat").count(), 0)
        MarketingCall.objects.all().delete()
        UnansweredCall.objects.all().delete()
        self.assertEqual(services.pool("repeat").count(), 1)
        MarketingCall.objects.create(agent=self.m1, lead=lead, outcome="needs_help", note="x", called_at=now)
        self.assertEqual(services.pool("repeat").count(), 0)


class CallBackTests(MarketingBase):
    def promise(self, lead, minutes_ago=5):
        now = timezone.now()
        return MarketingCall.objects.create(agent=self.m1, lead=lead, outcome="call_back", called_at=now - timedelta(hours=1),
                                            callback_at=now - timedelta(minutes=minutes_ago))

    def enable(self):
        c = services.campaign("callback")
        Campaign.objects.filter(pk=c.pk).update(smartflo_campaign_id="921", smartflo_list_id="922", active=True)

    def test_a_promised_call_back_that_has_come_due_is_in_the_call_back_pool_oldest_first(self):
        self.promise(self.ap1, 5)
        self.promise(self.ap2, 30)
        MarketingCall.objects.create(agent=self.m1, lead=self.ap3, outcome="call_back", called_at=timezone.now(), callback_at=timezone.now() + timedelta(hours=2))
        self.assertEqual([l.pk for l in services.pool("callback")], [self.ap2.pk, self.ap1.pk])

    def test_a_call_back_somebody_dealt_with_since_is_not_due_and_is_dropped_after_two_days(self):
        self.promise(self.ap1)
        MarketingCall.objects.create(agent=self.m1, lead=self.ap1, outcome="will_complete", called_at=timezone.now())
        self.assertEqual(services.pool("callback").count(), 0)
        old = MarketingCall.objects.create(agent=self.m1, lead=self.ap2, outcome="call_back", called_at=timezone.now() - timedelta(days=4),
                                           callback_at=timezone.now() - timedelta(days=3))
        self.assertEqual(services.pool("callback").count(), 0)
        self.assertTrue(old.pk)

    def test_three_calls_since_the_promise_ends_it(self):
        self.promise(self.ap1, 60)
        now = timezone.now()
        for i in range(3):
            UnansweredCall.objects.create(call_id=f"c{i}", campaign="callback", lead=self.ap1, status="missed", at=now - timedelta(minutes=20 - i))
        self.assertEqual(services.pool("callback").count(), 0)

    def test_until_the_call_back_campaign_runs_the_due_call_back_stays_in_its_own_campaign(self):
        self.promise(self.ap1)
        self.assertIn(self.ap1.pk, [l.pk for l in services.pool("approved")])
        self.enable()
        self.assertNotIn(self.ap1.pk, [l.pk for l in services.pool("approved")])
        self.assertEqual([l.pk for l in services.pool("callback")], [self.ap1.pk])

    def test_a_ringing_call_back_finds_its_customer_in_any_campaign(self):
        self.assertEqual(services.match_lead("9333333333", "callback").pk, self.pd1.pk)
        self.assertIsNone(services.match_lead("9333333333", "approved"))

    def test_push_sends_the_call_back_customers_to_the_call_back_list_once(self):
        self.enable()
        self.promise(self.ap1)
        sent, total, error = services.push_pool("callback", self.fake)
        self.assertEqual((sent, total, error), (1, 1, ""))
        self.assertEqual(services.push_pool("callback", self.fake)[0], 0)
        self.assertEqual(LeadPush.objects.filter(campaign__key="marketing_callback").count(), 1)


class RetryTests(MarketingBase):
    def test_a_customer_rung_without_success_is_sent_again_after_the_gap_but_not_before(self):
        now = timezone.now()
        services.push_pool("approved", self.fake, now=now - timedelta(hours=3))
        n = LeadPush.objects.filter(lead=self.ap1).count()
        self.assertEqual(n, 1)
        self.assertEqual(services.push_pool("approved", self.fake, now=now)[0], 0)         # Smartflo has not rung anybody yet: nothing to resend
        UnansweredCall.objects.create(call_id="x1", campaign="approved", lead=self.ap1, status="missed", at=now - timedelta(hours=2, minutes=50))
        sent, _total, _err = services.push_pool("approved", self.fake, now=now)
        self.assertEqual(sent, 1)                                                           # rung once, 3 hours ago: again
        self.assertEqual(LeadPush.objects.filter(lead=self.ap1).count(), 2)
        self.assertEqual(services.push_pool("approved", self.fake, now=now + timedelta(minutes=5))[0], 0)    # just sent

    def test_the_day_limit_of_calls_includes_calls_nobody_answered(self):
        now = timezone.now()
        for i in range(3):
            UnansweredCall.objects.create(call_id=f"y{i}", campaign="approved", lead=self.ap1, status="missed", at=now - timedelta(minutes=30 + i))
        self.assertNotIn(self.ap1.pk, [l.pk for l in services.pool("approved", now)])

    def test_push_to_deal_is_still_sent_once_a_day(self):
        now = timezone.now()
        services.push_pool("application", self.fake, now=now - timedelta(hours=3))
        UnansweredCall.objects.create(call_id="z1", campaign="application", lead=self.pd1, status="missed", at=now - timedelta(hours=2))
        self.assertEqual(services.push_pool("application", self.fake, now=now)[0], 0)


class CampaignScreensTests(MarketingBase):
    def test_every_campaign_has_a_card_and_a_smartflo_name_within_the_limit(self):
        r = self.get(self.mh, "campaigns").data
        self.assertEqual([c["key"] for c in r["campaigns"]], ["approved", "application", "missed", "repeat", "callback"])
        self.assertEqual({c["dialler_key"] for c in r["campaigns"]}, {"marketing", "marketing_application", "marketing_missed", "marketing_repeat", "marketing_callback"})
        from dialer.setup import SMARTFLO_NAME_MAX, clean_name
        for _k, camp in services.campaigns():
            self.assertLessEqual(len(clean_name(camp.label, "CRM", SMARTFLO_NAME_MAX)), 25)

    def test_the_head_can_put_an_agent_on_a_new_campaign(self):
        r = self.api(self.mh).put(f"/api/marketing/agents/{self.m2.pk}/campaign", {"campaign": "missed"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(AgentCampaign.objects.get(agent=self.m2).campaign, "missed")

    def test_the_agent_screen_for_a_missed_call_shows_the_segment_and_dashes_for_the_offer(self):
        from marketing.serializers import screen_pop
        lead = self.lead("MC9", "missed", "missed", "9810000001", "", timezone.now())
        pop = screen_pop(lead, self.m1)
        self.assertEqual((pop["segment"]["code"], pop["tier"], pop["offer"]["amount"]), ("P1", "P1", None))


class InboundReportTests(MarketingBase):
    def test_the_report_shows_the_number_dialled_and_the_key_pressed_without_full_numbers(self):
        from io import StringIO
        from django.core.management import call_command
        rec = inbound("m1", "missed", "9810000001", timezone.now() - timedelta(hours=1))
        rec.update({"did_number": "+911400005438", "dtmf_input": "2", "answered_seconds": 0})
        client = mock.Mock()
        client.call_records.return_value = {"count": 1, "results": [rec]}
        out = StringIO()
        with mock.patch("marketing.management.commands.pull_calls.dv.get_client", return_value=client):
            call_command("pull_calls", "--inbound-report", stdout=out)
        text = out.getvalue()
        self.assertIn("'…5438'", text)
        self.assertIn("'2'", text)
        self.assertNotIn("1400005438", text)
