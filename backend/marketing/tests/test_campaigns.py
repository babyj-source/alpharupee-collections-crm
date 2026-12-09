"""The three campaigns added to Marketing: Missed callback (sales), Repeat (closed loan) and Call back."""
from datetime import timedelta
from unittest import mock

from django.utils import timezone

from dialer import views as dv
from dialer.models import Campaign
from marketing import records, repeat, services
from marketing.models import AgentCampaign, LeadPush, LosLead, MarketingCall, UnansweredCall

from .test_marketing import MarketingBase


def dialled(call_id, status, number, when, campaign="CRM Mkt Approved", answered_by_customer=True, agent=False):
    """An outbound record of a Marketing campaign. answered_by_customer: the call flow has a Customer step Smartflo marks Answered."""
    flow = [{"type": "init"}, {"type": "Dialer"}, {"type": "Dialer Campaign", "name": campaign}]
    if answered_by_customer:
        flow.append({"type": "Customer", "dialst": "Answered"})
    if agent:
        flow.append({"type": "Agent", "num": "0707000001"})
    flow.append({"type": "Hangup"})
    return {"call_id": call_id, "date": timezone.localtime(when).strftime("%Y-%m-%d"), "time": timezone.localtime(when).strftime("%H:%M:%S"),
            "status": status, "direction": "outbound", "client_number": "+91" + number, "call_flow": flow, "missed_agents": [],
            "dialer_call_details": {"campaign_name": campaign}}


class MissedCallbackTests(MarketingBase):
    def pull(self, recs, now=None):
        client = mock.Mock()
        client.call_records.return_value = {"count": len(recs), "results": recs}
        now = now or timezone.now()
        return records.pull(client, now - timedelta(hours=3), now)

    def test_a_customer_who_answered_but_no_agent_was_free_becomes_a_case(self):
        now = timezone.now()
        self.lead("A9", "approved", "offer", "9810000044", "Zoya Khan", now - timedelta(hours=1))
        AL = LosLead.objects.get(application_id="A9")
        LosLead.objects.filter(pk=AL.pk).update(offer_amount=5000, offer_product="P3", roi_rate="1", roi_unit="day", tenure_days=14)
        out = self.pull([dialled("d1", "dropped", "9810000044", now - timedelta(minutes=20)),             # answered, nobody free: a case
                         dialled("d2", "missed", "9810000055", now - timedelta(minutes=19), answered_by_customer=False),      # did not pick up
                         dialled("d3", "answered", "9810000066", now - timedelta(minutes=18), agent=True)], now)              # talked to an agent
        self.assertEqual((out["read"], out["kept"], out["cases"]), (3, 2, 1))
        lead = LosLead.objects.get(campaign="missed")
        self.assertEqual((lead.mobile, lead.reason, lead.in_pool, lead.name, lead.offer_product), ("919810000044", "missed", True, "Zoya Khan", "P3"))
        self.assertEqual(float(lead.offer_amount), 5000)
        self.assertLess(abs(lead.last_activity - (now - timedelta(minutes=20))), timedelta(seconds=1))
        self.assertTrue(UnansweredCall.objects.get(call_id="d1").customer_answered)
        self.assertFalse(UnansweredCall.objects.get(call_id="d2").customer_answered)

    def test_a_customer_who_hung_up_while_waiting_is_also_a_case(self):
        now = timezone.now()
        self.pull([dialled("d1", "missed", "9810000044", now - timedelta(minutes=20))], now)
        self.assertEqual(LosLead.objects.filter(campaign="missed").count(), 1)

    def test_running_it_again_or_dropping_twice_does_not_start_another_case(self):
        now = timezone.now()
        recs = [dialled("d1", "dropped", "9810000044", now - timedelta(minutes=50)), dialled("d2", "dropped", "9810000044", now - timedelta(minutes=20))]
        self.pull(recs, now)
        self.pull(recs, now)
        self.assertEqual(LosLead.objects.filter(campaign="missed").count(), 1)

    def test_a_call_of_the_missed_callback_campaign_itself_does_not_start_a_new_case(self):
        now = timezone.now()
        self.pull([dialled("d1", "dropped", "9810000044", now - timedelta(minutes=20), campaign="CRM Mkt Missed Callback")], now)
        self.assertFalse(LosLead.objects.filter(campaign="missed").exists())
        self.assertEqual(UnansweredCall.objects.get(call_id="d1").campaign, "missed")

    def test_a_customer_an_agent_spoke_to_later_closes_the_case_and_stays_closed(self):
        now = timezone.now()
        recs = [dialled("d1", "dropped", "9810000044", now - timedelta(minutes=50)), dialled("d2", "answered", "9810000044", now - timedelta(minutes=20), agent=True)]
        out = self.pull(recs, now)
        self.assertEqual(out["closed"], 1)
        self.assertFalse(LosLead.objects.get(campaign="missed").in_pool)
        self.pull(recs, now)
        self.assertFalse(LosLead.objects.get(campaign="missed").in_pool)
        self.assertEqual(LosLead.objects.filter(campaign="missed").count(), 1)

    def test_a_customer_with_an_active_loan_is_not_a_marketing_case(self):
        from loans.models import Loan
        Loan.objects.filter(pk=Loan.objects.first().pk).update(borrower_mobile="9810000009", operational_status="0")
        self.pull([dialled("d1", "dropped", "9810000009", timezone.now() - timedelta(minutes=5))])
        self.assertFalse(LosLead.objects.filter(campaign="missed").exists())

    def test_a_case_goes_stale_after_four_days(self):
        old = self.lead("MCold", "missed", "missed", "9810000001", "", timezone.now() - timedelta(days=5))
        self.pull([])
        old.refresh_from_db()
        self.assertFalse(old.in_pool)

    def test_while_the_missed_campaign_runs_its_customer_is_not_rung_by_the_source_campaign(self):
        now = timezone.now()
        mine = self.lead("A7", "approved", "offer", "9810000077", "Ravi Two", now - timedelta(hours=1))
        self.pull([dialled("d1", "dropped", "9810000077", now - timedelta(minutes=5))], now)
        self.assertIn(mine.pk, [l.pk for l in services.pool("approved")])
        c = services.campaign("missed")
        Campaign.objects.filter(pk=c.pk).update(smartflo_campaign_id="931", smartflo_list_id="932", active=True)
        self.assertNotIn(mine.pk, [l.pk for l in services.pool("approved")])
        self.assertEqual([l.name for l in services.pool("missed")], ["Ravi Two"])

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



class ListResetTests(MarketingBase):
    """marketing_list_reset: empty the Smartflo list of a campaign and send the CRM's own customers again."""

    def run_cmd(self, *args, leads=None):
        from io import StringIO
        from django.core.management import call_command
        client = mock.Mock()
        state = {"leads": list(leads if leads is not None else [])}
        client.list_leads.side_effect = lambda list_id, **k: [dict(x) for x in state["leads"]]

        def delete(list_id, field, ids):
            state["leads"] = [x for x in state["leads"] if x["lead_id"] not in ids]
        client.delete_leads.side_effect = delete
        out = StringIO()
        with mock.patch.object(dv, "get_client", return_value=client), mock.patch.object(dv, "enabled", return_value=True), \
                mock.patch("marketing.management.commands.marketing_list_reset.sleep"):
            call_command("marketing_list_reset", "approved", *args, stdout=out)
        return client, out.getvalue()

    def entries(self):
        # two customers this CRM holds (A1, A2) and two it does not (another environment's)
        return [{"lead_id": f"L{i}", "field_0": "9", "field_2": app, "call_count": 0, "dial_status": "", "available_at": ""} for i, app in enumerate(["A1", "A2", "U-9", "U-8"])]

    def test_without_clear_it_only_counts(self):
        client, text = self.run_cmd(leads=self.entries())
        self.assertIn("4 entries in the Smartflo list", text)
        self.assertIn("2 are customers this CRM holds, 2 are not in this CRM", text)
        self.assertIn("Nothing was changed", text)
        client.delete_leads.assert_not_called()
        client.bulk_add_leads.assert_not_called()

    def test_clear_empties_the_list_forgets_todays_sends_and_sends_the_pool_again(self):
        LeadPush.objects.create(campaign=self.camp, lead=self.ap1, pushed_on=timezone.localdate())
        LeadPush.objects.create(campaign=self.camp2, lead=self.pd1, pushed_on=timezone.localdate())      # another campaign: untouched
        client, text = self.run_cmd("--clear", leads=self.entries())
        self.assertIn("removed 4 entries", text)
        self.assertIn("forgot 1 of today's sends", text)
        self.assertEqual(client.delete_leads.call_args[0][1], "lead_id")
        sent = [r["field_2"] for c in client.bulk_add_leads.call_args_list for r in c[0][1]]
        self.assertEqual(sorted(sent), ["A1", "A2", "A3"])                 # the whole Approved pool, A1 included
        self.assertEqual(LeadPush.objects.filter(campaign=self.camp2).count(), 1)
        self.assertEqual(LeadPush.objects.filter(campaign=self.camp).count(), 3)

    def test_no_push_leaves_sending_to_the_button(self):
        client, text = self.run_cmd("--clear", "--no-push", leads=self.entries())
        client.bulk_add_leads.assert_not_called()
        self.assertIn("Not sending", text)

    def test_it_refuses_while_agents_are_signed_in(self):
        from django.core.management.base import CommandError
        from dialer.models import DialerSession
        DialerSession.objects.create(user=self.m1, campaign=self.camp, token_enc="x", token_expires_at=timezone.now() + timedelta(hours=1))
        with self.assertRaises(CommandError):
            self.run_cmd("--clear", leads=self.entries())
        client, text = self.run_cmd("--clear", "--force", leads=self.entries())
        self.assertIn("removed 4 entries", text)

    def test_unknown_campaign_and_unset_ids(self):
        from io import StringIO
        from django.core.management import call_command
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command("marketing_list_reset", "nonsense", stdout=StringIO())


class ListResetLagTests(MarketingBase):
    """Smartflo goes on showing entries after it has deleted them, and refuses a second delete of them."""

    def test_it_waits_for_the_list_to_settle_and_goes_on_until_it_is_empty(self):
        from io import StringIO
        from django.core.management import call_command
        from dialer.smartflo import SmartfloError
        entries = [{"lead_id": f"L{i:03d}", "field_0": "9", "field_2": f"U-{i}", "call_count": 0, "dial_status": "", "available_at": ""} for i in range(250)]
        state = {"alive": list(entries), "deleted": set(), "stale_reads": 2}
        client = mock.Mock()

        def list_leads(list_id, **k):
            if state["stale_reads"] > 0 and state["deleted"]:      # right after a delete Smartflo still shows what it deleted
                state["stale_reads"] -= 1
                return [dict(x) for x in entries if x["lead_id"] in state["deleted"]][:100]
            return [dict(x) for x in state["alive"]][:100]            # no next-page: always the first 100

        def delete(list_id, field, ids):
            if any(i in state["deleted"] for i in ids):
                raise SmartfloError("Invalid or Deleted Data")
            state["deleted"].update(ids)
            state["alive"] = [x for x in state["alive"] if x["lead_id"] not in state["deleted"]]
            state["stale_reads"] = 2

        client.list_leads.side_effect = list_leads
        client.delete_leads.side_effect = delete
        out = StringIO()
        with mock.patch.object(dv, "get_client", return_value=client), mock.patch.object(dv, "enabled", return_value=True), \
                mock.patch("marketing.management.commands.marketing_list_reset.sleep"):
            call_command("marketing_list_reset", "approved", "--clear", "--no-push", stdout=out)
        self.assertEqual(state["alive"], [])
        self.assertIn("removed 250 entries", out.getvalue())
        self.assertIn("at least 100 entries", out.getvalue())
        client.delete_lead.assert_not_called()

    def test_a_second_delete_that_smartflo_calls_already_done_is_not_an_error(self):
        from io import StringIO
        from django.core.management import call_command
        from dialer.smartflo import SmartfloError
        entries = [{"lead_id": f"L{i}", "field_0": "9", "field_2": f"U-{i}", "call_count": 0, "dial_status": "", "available_at": ""} for i in range(3)]
        client = mock.Mock()
        client.list_leads.return_value = [dict(x) for x in entries]
        client.delete_leads.side_effect = SmartfloError("Invalid or Deleted Data")
        out = StringIO()
        with mock.patch.object(dv, "get_client", return_value=client), mock.patch.object(dv, "enabled", return_value=True), \
                mock.patch("marketing.management.commands.marketing_list_reset.sleep"):
            call_command("marketing_list_reset", "approved", "--clear", "--no-push", stdout=out)
        self.assertIn("removed 0 entries", out.getvalue())          # nothing is counted as removed twice
        client.delete_lead.assert_not_called()                      # and 'already deleted' does not start deleting one by one
        self.assertNotIn("Smartflo refused", out.getvalue())
