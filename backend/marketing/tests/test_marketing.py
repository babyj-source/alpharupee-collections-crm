from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.urls import URLPattern, URLResolver, get_resolver
from django.utils import timezone
from rest_framework.permissions import AllowAny, IsAuthenticated

from accounts.models import AuditLog, User
from accounts.permissions import IsSettled
from dialer import views as dv
from dialer.models import Campaign, DialAttempt, DialerProfile, DialerSession
from dialer.tests.test_dialer import ON, FakeSmartflo
from loans.tests.test_workflow import Base
from marketing import agent as mkt_agent
from loans.models import Loan
from marketing import services
from marketing.models import AgentCampaign, AgentStatus, LeadAttempt, LeadPush, LosLead, MarketingCall, TargetSetting


def all_patterns(patterns=None, prefix=""):
    for p in (patterns if patterns is not None else get_resolver().url_patterns):
        if isinstance(p, URLResolver):
            yield from all_patterns(p.url_patterns, prefix + str(p.pattern))
        elif isinstance(p, URLPattern):
            yield prefix + str(p.pattern), p.callback


def concrete(route):
    import re
    route = re.sub(r"<int:\w+>", "1", route)
    route = re.sub(r"<str:\w+>", "x", route)
    route = re.sub(r"<\w+:\w+>", "x", route)
    return "/" + route.lstrip("^")


@ON
class MarketingBase(Base):
    def setUp(self):
        super().setUp()
        self.mh = User.objects.create_user("mh@x.com", "pw", name="Mkt Head", mobile="919000000011", role="mkt_head")
        self.m1 = User.objects.create_user("m1@x.com", "pw", name="Mkt One", mobile="919000000012", role="mkt_agent")
        self.m2 = User.objects.create_user("m2@x.com", "pw", name="Mkt Two", mobile="919000000013", role="mkt_agent")
        self.fake = FakeSmartflo()
        for p in (mock.patch.object(dv, "get_client", return_value=self.fake), mock.patch.object(dv, "in_window", return_value=True)):
            p.start()
            self.addCleanup(p.stop)
        DialerProfile.objects.create(user=self.m1, smartflo_email="m1@smartflo.test", agent_number="0707000001")
        DialerProfile.objects.create(user=self.m2, smartflo_email="m2@smartflo.test", agent_number="0707000002")
        self.camp = services.campaign("approved")
        Campaign.objects.filter(pk=self.camp.pk).update(smartflo_campaign_id="901", smartflo_list_id="902", active=True)
        self.camp.refresh_from_db()
        self.camp2 = services.campaign("application")
        Campaign.objects.filter(pk=self.camp2.pk).update(smartflo_campaign_id="911", smartflo_list_id="912", active=True)
        self.camp2.refresh_from_db()
        now = timezone.now()
        self.ap1 = self.lead("A1", "approved", "esign", "9111111111", "Asha Rao", now - timedelta(hours=2))
        self.ap2 = self.lead("A2", "approved", "offer", "9222222222", "Ravi Kumar", now - timedelta(hours=1))
        self.ap3 = self.lead("A3", "approved", "mandate", "9444444444", "Meena Das", now - timedelta(hours=3))
        self.pd1 = self.lead("P1", "application", "selfie", "9333333333", "Sunil Roy", now - timedelta(hours=1))
        self.pd2 = self.lead("P2", "application", "pan", "9555555555", "Geeta Nair", now - timedelta(minutes=30))
        AgentCampaign.objects.create(agent=self.m1, campaign="approved")
        AgentCampaign.objects.create(agent=self.m2, campaign="application")

    @staticmethod
    def lead(app, campaign, reason, mobile, name, at, in_pool=True):
        return LosLead.objects.create(application_id=app, campaign=campaign, reason=reason, name=name, mobile="91" + mobile, stage="S", status="T",
                                      last_activity=at, in_pool=in_pool)

    def post(self, user, path, body=None):
        return self.api(user).post(f"/api/marketing/{path}", body or {}, format="json")

    def get(self, user, path):
        return self.api(user).get(f"/api/marketing/{path}")

    def start(self, user=None):
        return self.post(user or self.m1, "me/start", {"smartflo_password": "Sm@rtflo-pass"})

    def live(self, number="9111111111", cid="c-1", status="ringing"):
        self.fake.live = {"data": [{"call_id": cid, "customer_number": number, "status": status}]}


class AccessTests(MarketingBase):
    def test_no_collections_endpoint_is_open_to_marketing(self):
        """Every route that has no allow_marketing flag must refuse both Marketing roles, for GET and POST. A new Collections route is covered too."""
        checked = 0
        for route, cb in all_patterns():
            cls = getattr(cb, "cls", None)
            if cls is None or getattr(cls, "allow_marketing", False):
                continue
            perms = list(getattr(cls, "permission_classes", []))
            if any(p in (AllowAny, IsAuthenticated) for p in perms):
                continue          # the sign-in, sign-out and webhook routes, which have no role gate of their own
            for user in (self.mh, self.m1):
                for method in ("get", "post"):
                    r = getattr(self.api(user), method)(concrete(route), {}, format="json")
                    self.assertEqual(r.status_code, 403, f"{method.upper()} {route} as {user.role}: {r.status_code}")
            checked += 1
        self.assertGreater(checked, 40)

    def test_whatsapp_chat_is_closed_to_marketing(self):
        for path in ("/api/messaging/whatsapp/chat?loan=1", "/api/messaging/whatsapp/inbox"):
            self.assertEqual(self.api(self.mh).get(path).status_code, 403, path)

    def test_marketing_cannot_use_the_head_or_collections_screens(self):
        for path in ("/api/loans", "/api/dashboard", "/api/mis", "/api/dialer/pools", "/api/priority", "/api/users"):
            self.assertEqual(self.api(self.mh).get(path).status_code, 403, path)

    def test_marketing_screens_are_closed_to_collections_and_agent_cannot_open_head_screens(self):
        for u in (self.head, self.a1):
            self.assertEqual(self.get(u, "overview").status_code, 403)
            self.assertEqual(self.get(u, "me/status").status_code, 403)
        for path in ("overview", "leads", "agents", "campaigns", "calls"):
            self.assertEqual(self.get(self.m1, path).status_code, 403, path)
        self.assertEqual(self.get(self.mh, "me/status").status_code, 403)        # the Head has no calling screen
        self.assertEqual(self.get(self.mh, "overview").status_code, 200)

    def test_marketing_cannot_reveal_a_collections_borrower_number(self):
        for u in (self.m1,):
            self.assertEqual(self.api(u).post(f"/api/loans/{self.l1.pk}/mobile", {"which": "borrower"}, format="json").status_code, 403)

    def test_users_can_be_made_with_the_marketing_roles(self):
        admin = User.objects.create_user("ad@x.com", "pw", name="Ad", mobile="919000000009", role="admin")
        r = self.api(admin).post("/api/users", {"email": "new@x.com", "name": "New", "mobile": "9876543299", "role": "mkt_agent"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["user"]["role"], "mkt_agent")


class LeadListTests(MarketingBase):
    def test_head_sees_the_abandoned_applications_furthest_along_first_with_masked_numbers(self):
        r = self.get(self.mh, "leads?campaign=approved").json()
        self.assertEqual([x["application_id"] for x in r["results"]], ["A1", "A3", "A2"])        # e-sign, mandate, offer
        r = self.get(self.mh, "leads").json()
        self.assertNotIn("9111111111", str(r))
        self.assertEqual(r["results"][0]["mobile"], "XXXXXXXX1111")
        self.assertEqual(r["results"][0]["reason_label"], "E-sign not completed")
        self.assertEqual(self.get(self.mh, "leads?campaign=application").json()["count"], 2)
        self.assertEqual(self.get(self.mh, "leads?reason=bank").json()["count"], 0)
        self.assertEqual(self.get(self.mh, "leads?q=ravi").json()["count"], 1)
        LosLead.objects.filter(pk=self.ap1.pk).update(in_pool=False)
        self.assertEqual(self.get(self.mh, "leads").json()["count"], 4)
        self.assertEqual(self.get(self.mh, "leads?in_pool=0").json()["count"], 5)

    def test_detail_shows_marketing_history_and_the_download_is_logged(self):
        MarketingCall.objects.create(agent=self.m1, lead=self.ap1, outcome="needs_help", note="wants a lower EMI", called_at=timezone.now())
        d = self.get(self.mh, f"leads/{self.ap1.pk}").json()
        self.assertEqual(d["calls"][0]["outcome"], "needs_help")
        r = self.get(self.mh, "leads/export.csv")
        self.assertEqual(r.status_code, 200)
        body = r.content.decode()
        self.assertIn("A1", body)
        self.assertNotIn("9111111111", body)
        self.assertTrue(AuditLog.objects.filter(action="mkt_list_downloaded").exists())

    def test_the_overdue_list_and_payment_links_are_gone_from_marketing(self):
        for path in ("customers", "messages/bulk"):
            self.assertEqual(self.api(self.mh).get(f"/api/marketing/{path}").status_code, 404, path)


class PoolTests(MarketingBase):
    def apps(self, key="approved"):
        return [l.application_id for l in services.pool(key)]

    def attempt(self, lead, n=1, connected=False):
        s = DialerSession.objects.create(user=self.m1, campaign=self.camp, token_enc="x", token_expires_at=timezone.now() + timedelta(hours=1))
        for i in range(n):
            a = DialAttempt.objects.create(session=s, call_id=f"k{lead.pk}-{i}", started_at=timezone.now(), connected_at=timezone.now() if connected else None)
            LeadAttempt.objects.create(attempt=a, lead=lead)

    def test_each_campaign_has_its_own_leads_furthest_in_the_journey_first_then_most_recent(self):
        self.assertEqual(self.apps("approved"), ["A1", "A3", "A2"])           # e-sign, mandate, offer
        self.assertEqual(self.apps("application"), ["P1", "P2"])              # selfie before PAN
        l = self.lead("A4", "approved", "esign", "9666666666", "New Esign", timezone.now() - timedelta(minutes=5))
        self.assertEqual(self.apps("approved")[:2], ["A4", "A1"])            # same step: the most recently active first

    def test_leads_that_left_the_pool_are_not_called(self):
        LosLead.objects.filter(pk=self.ap2.pk).update(in_pool=False)
        self.assertEqual(self.apps(), ["A1", "A3"])

    def test_three_attempts_a_day_and_spoken_customers_drop_out(self):
        self.attempt(self.ap1, 3)
        self.assertEqual(self.apps(), ["A3", "A2"])
        self.attempt(self.ap3, 1, connected=True)
        self.assertEqual(self.apps(), ["A2"])

    def test_no_answer_does_not_close_a_lead_but_the_other_outcomes_do(self):
        now = timezone.now()
        MarketingCall.objects.create(agent=self.m1, lead=self.ap1, outcome="no_answer", called_at=now)
        MarketingCall.objects.create(agent=self.m1, lead=self.ap2, outcome="will_complete", called_at=now)
        self.assertEqual(self.apps(), ["A1", "A3"])

    def test_not_interested_wrong_number_and_took_a_loan_stay_out_for_days(self):
        old = timezone.now() - timedelta(days=3)
        for lead, o in ((self.ap1, "not_interested"), (self.ap2, "wrong_number"), (self.ap3, "took_loan")):
            MarketingCall.objects.create(agent=self.m1, lead=lead, outcome=o, called_at=old)
        self.assertEqual(self.apps(), [])

    def test_a_call_back_waits_for_its_time_and_then_comes_back_even_after_a_talk_today(self):
        now = timezone.now()
        self.attempt(self.ap1, 1, connected=True)
        MarketingCall.objects.create(agent=self.m1, lead=self.ap1, outcome="call_back", callback_at=now + timedelta(hours=2), called_at=now)
        self.assertNotIn("A1", self.apps())
        MarketingCall.objects.filter(lead=self.ap1).update(callback_at=now - timedelta(minutes=1))
        self.assertIn("A1", self.apps())

    def test_push_sends_each_lead_once_a_day_in_journey_order_and_again_when_a_call_back_is_due(self):
        sent, total, error = services.push_pool("approved", self.fake, by=self.mh)
        self.assertEqual((sent, total, error), (3, 3, ""))
        call = [c for c in self.fake.calls if c[0] == "bulk_add_leads"][0]
        self.assertEqual(call[1], "902")
        self.assertEqual([r["field_2"] for r in call[2]], ["A1", "A3", "A2"])
        self.assertEqual(call[2][0], {"field_0": "9111111111", "field_1": "Asha Rao", "field_2": "A1"})
        self.assertEqual(services.push_pool("approved", self.fake)[0], 0)
        now = timezone.now()
        MarketingCall.objects.create(agent=self.m1, lead=self.ap1, outcome="call_back", callback_at=now + timedelta(seconds=1), called_at=now)
        LeadPush.objects.filter(lead=self.ap1).update(pushed_at=now - timedelta(hours=1))
        self.assertEqual(services.push_pool("approved", self.fake, now=now + timedelta(minutes=5))[0], 1)
        self.assertEqual(services.push_pool("approved", self.fake, now=now + timedelta(minutes=6))[0], 0)
        self.assertEqual(services.push_pool("application", self.fake)[0], 2)
        self.assertEqual([c for c in self.fake.calls if c[0] == "bulk_add_leads"][-1][1], "912")

    def test_collections_screens_do_not_list_the_marketing_campaigns(self):
        r = self.api(self.head).get("/api/dialer/pools").json()
        self.assertFalse({"marketing", "marketing_application"} & {p["key"] for p in r["pools"]})
        r = self.api(self.a1).post("/api/dialer/session/start", {"campaign": "marketing", "smartflo_password": "x"}, format="json")
        self.assertEqual(r.status_code, 400)


class AssignmentTests(MarketingBase):
    def test_head_puts_an_agent_on_a_campaign_and_it_is_audited(self):
        AgentCampaign.objects.all().delete()
        r = self.api(self.mh).put(f"/api/marketing/agents/{self.m1.pk}/campaign", {"campaign": "application"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(services.assigned_key(self.m1), "application")
        self.assertTrue(AuditLog.objects.filter(action="mkt_agent_assigned", detail="none -> application").exists())
        self.assertEqual(self.api(self.mh).put(f"/api/marketing/agents/{self.m1.pk}/campaign", {"campaign": "x"}, format="json").status_code, 400)
        self.assertEqual(self.api(self.m1).put(f"/api/marketing/agents/{self.m1.pk}/campaign", {"campaign": "approved"}, format="json").status_code, 403)
        rows = {a["id"]: a["campaign"] for a in self.get(self.mh, "agents").json()["agents"]}
        self.assertEqual(rows[self.m1.pk], "application")

    def test_moving_a_signed_in_agent_signs_them_out_of_the_old_campaign(self):
        self.start()
        r = self.api(self.mh).put(f"/api/marketing/agents/{self.m1.pk}/campaign", {"campaign": "application"}, format="json")
        self.assertTrue(r.json()["signed_out"])
        self.assertFalse(DialerSession.objects.filter(user=self.m1, ended_at__isnull=True).exists())
        self.start()
        self.assertIn(("session_create", "agent-token", "911"), self.fake.calls)

    def test_an_agent_with_no_campaign_cannot_start(self):
        AgentCampaign.objects.filter(agent=self.m1).delete()
        r = self.start()
        self.assertEqual(r.status_code, 400)
        self.assertIn("campaign", r.json()["detail"])


class AgentFlowTests(MarketingBase):
    def test_start_signs_in_to_the_agents_campaign_and_fills_its_list_once(self):
        r = self.start()
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["push"]["sent"], 3)
        self.assertIn(("session_create", "agent-token", "901"), self.fake.calls)
        self.assertEqual(AgentStatus.objects.filter(agent=self.m1, state="available", ended_at__isnull=True).count(), 1)
        self.start(self.m2)
        pushes = [c for c in self.fake.calls if c[0] == "bulk_add_leads"]
        self.assertEqual([c[1] for c in pushes], ["902", "912"])         # each campaign's own list, once

    def test_start_is_refused_while_the_campaign_is_paused(self):
        Campaign.objects.filter(pk=self.camp.pk).update(active=False)
        r = self.start()
        self.assertEqual(r.status_code, 400)
        self.assertIn("not running", r.json()["detail"])

    def test_the_lead_opens_when_the_call_connects(self):
        self.start()
        self.live("9222222222", "c-7", "answered")
        d = self.get(self.m1, "me/session").json()
        self.assertEqual(d["call"]["phase"], "connected")
        self.assertEqual(d["current"]["application_id"], "A2")
        self.assertEqual(d["current"]["reason_label"], "Approved, has not accepted the offer")
        self.assertEqual(d["current"]["mobile"], "XXXXXXXX2222")
        self.assertTrue(LeadAttempt.objects.filter(lead=self.ap2, attempt__session__user=self.m1).exists())

    def test_the_connected_call_shows_the_whole_details_panel(self):
        LosLead.objects.filter(pk=self.ap3.pk).update(offer_amount=5000, offer_product="P2", roi_rate=1, roi_unit="day", tenure_days=14)
        self.start()
        self.live("9444444444", "c-9", "answered")
        d = self.get(self.m1, "me/session").json()["current"]
        self.assertEqual(d["segment"], {"code": "E", "name": "Accepted, Mandate/E-Sign Pending"})
        self.assertEqual(d["tier"], "Hottest")
        self.assertEqual((d["application_id"], d["name"], d["mobile_screen"]), ("A3", "Meena Das", "94••••4444"))
        self.assertEqual(d["offer"]["amount"], 5000.0)
        self.assertEqual((d["offer"]["product"], d["offer"]["roi_rate"], d["offer"]["roi_unit"], d["offer"]["tenure_days"]), ("P2", 1.0, "day", 14))
        self.assertEqual(d["offer"]["repayment"], 5700.0)                 # 5,000 + 1% a day for 14 days
        self.assertEqual(d["last_event"], "mandate_esign_abandoned")
        self.assertEqual(d["group"], "Telesales")
        self.assertEqual(d["agent"], {"number": "0707000001", "name": self.m1.name})
        self.assertTrue(d["abandoned_at"])

    def test_details_panel_without_an_offer_or_segment(self):
        LosLead.objects.filter(pk=self.pd1.pk).update(in_pool=True)
        from marketing.serializers import screen_pop
        d = screen_pop(LosLead.objects.get(pk=self.pd1.pk), self.m2, "x")
        self.assertEqual((d["segment"]["code"], d["tier"]), ("", ""))
        self.assertEqual(d["segment"]["name"], "Selfie not done")
        self.assertIsNone(d["offer"]["amount"])
        self.assertIsNone(d["offer"]["repayment"])

    def test_a_customer_of_the_other_campaign_does_not_open(self):
        self.start()
        self.live("9333333333", "c-8", "answered")          # a Push to Deal customer on an approved-campaign agent's line
        d = self.get(self.m1, "me/session").json()
        self.assertIsNone(d["current"])

    def answered_and_ended(self, number="9111111111"):
        self.start()
        self.live(number, "c-1", "answered")
        self.get(self.m1, "me/session")
        self.fake.live = {"data": []}
        self.get(self.m1, "me/session")                      # the call has ended

    def test_outcome_is_saved_in_marketing_records_only_and_smartflo_is_told(self):
        self.answered_and_ended()
        with mock.patch.object(dv, "_status_id", return_value="55"):
            r = self.post(self.m1, "me/outcome", {"lead": self.ap1.pk, "outcome": "will_complete", "note": "will sign tonight"})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["released"], r.json())
        c = MarketingCall.objects.get(lead=self.ap1, outcome="will_complete")
        self.assertEqual(c.agent, self.m1)
        self.assertIn("disposition", self.fake.names())
        self.l1.refresh_from_db()
        self.assertEqual((self.l1.crm_status, self.l1.last_disposition), ("new", ""))      # Collections' fields untouched
        self.assertNotIn(self.ap1.application_id, [l.application_id for l in services.pool("approved")])

    def test_call_back_needs_a_future_time_within_a_week_and_needs_help_needs_a_note(self):
        self.answered_and_ended()
        soon = timezone.now() + timedelta(hours=3)
        for body in ({}, {"callback_at": str(timezone.now() - timedelta(hours=1))}, {"callback_at": str(timezone.now() + timedelta(days=9))}):
            r = self.post(self.m1, "me/outcome", {"lead": self.ap1.pk, "outcome": "call_back", **body})
            self.assertEqual(r.status_code, 400, body)
        self.assertEqual(self.post(self.m1, "me/outcome", {"lead": self.ap1.pk, "outcome": "needs_help"}).status_code, 400)
        with mock.patch.object(dv, "_status_id", return_value="55"):
            self.assertEqual(self.post(self.m1, "me/outcome", {"lead": self.ap1.pk, "outcome": "needs_help", "note": "lower EMI"}).status_code, 200)
            r = self.post(self.m1, "me/outcome", {"lead": self.ap1.pk, "outcome": "call_back", "callback_at": soon.isoformat()})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(MarketingCall.objects.get(lead=self.ap1).outcome, "call_back")      # one call, one outcome: the later save replaced the first

    def test_the_old_overdue_outcomes_are_refused(self):
        self.answered_and_ended()
        for o in ("promise", "paid_today", "link_requested", "refuses"):
            self.assertEqual(self.post(self.m1, "me/outcome", {"lead": self.ap1.pk, "outcome": o}).status_code, 400, o)

    def test_an_agent_cannot_write_an_outcome_for_a_lead_not_on_their_line(self):
        self.start()
        self.assertEqual(self.post(self.m1, "me/outcome", {"lead": self.ap2.pk, "outcome": "not_interested"}).status_code, 404)
        self.assertEqual(self.post(self.m1, "me/outcome", {"lead": 99999, "outcome": "not_interested"}).status_code, 404)

    def test_an_unanswered_call_is_logged_as_no_answer_by_itself(self):
        self.start()
        self.live("9111111111", "c-1", "ringing")
        self.get(self.m1, "me/session")
        self.fake.live = {"data": []}
        self.get(self.m1, "me/session")
        c = MarketingCall.objects.get(lead=self.ap1)
        self.assertEqual(c.outcome, "no_answer")
        self.assertTrue(c.note.startswith("Automatic"))
        self.assertEqual(Loan.objects.get(pk=self.l1.pk).last_disposition, "")
        self.assertIn("A1", [l.application_id for l in services.pool("approved")])        # no answer does not close the lead

    def test_break_and_back_pause_smartflo_and_keep_the_time(self):
        self.start()
        r = self.post(self.m1, "me/break", {"reason": "lunch"})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn(("session_call", "agent-token", "901", False), self.fake.calls)
        self.assertTrue(AgentStatus.objects.filter(agent=self.m1, state="break", ended_at__isnull=True).exists())
        self.assertEqual({x["id"]: x["state"] for x in services.live_board()}[self.m1.pk], "break")
        self.post(self.m1, "me/back")
        self.assertTrue(AgentStatus.objects.filter(agent=self.m1, state="available", ended_at__isnull=True).exists())
        self.assertEqual(AgentStatus.objects.filter(agent=self.m1, state="break").exclude(ended_at=None).count(), 1)

    def test_stop_ends_the_session_and_the_availability_row(self):
        self.start()
        self.post(self.m1, "me/stop")
        self.assertFalse(DialerSession.objects.filter(ended_at__isnull=True).exists())
        self.assertFalse(AgentStatus.objects.filter(ended_at__isnull=True).exists())

    def test_collections_live_view_does_not_show_marketing_agents(self):
        self.start()
        r = self.api(self.head).get("/api/dialer/live").json()
        self.assertEqual(r["agents"], [])


class NumbersTests(MarketingBase):
    def make_attempts(self):
        s = DialerSession.objects.create(user=self.m1, campaign=self.camp, token_enc="x", token_expires_at=timezone.now() + timedelta(hours=1))
        now = timezone.now()
        a = DialAttempt.objects.create(session=s, call_id="1", started_at=now - timedelta(minutes=10), connected_at=now - timedelta(minutes=9),
                                       ended_at=now - timedelta(minutes=7), state="ended")
        b = DialAttempt.objects.create(session=s, call_id="2", started_at=now - timedelta(minutes=5), state="ended", ended_at=now - timedelta(minutes=4))
        LeadAttempt.objects.create(attempt=a, lead=self.ap1)
        LeadAttempt.objects.create(attempt=b, lead=self.ap2)
        return s, a

    def test_dials_connect_rate_talk_time_and_outcomes(self):
        _s, a = self.make_attempts()
        MarketingCall.objects.create(agent=self.m1, lead=self.ap1, attempt=a, outcome="will_complete", called_at=a.started_at)
        d = self.get(self.mh, "overview").json()
        t = d["totals"]
        self.assertEqual((t["dials"], t["connected"], t["connect_rate"], t["spoken"], t["will_complete"], t["talk_seconds"]), (2, 1, 50, 1, 1, 120))
        row = [x for x in d["agents"] if x["id"] == self.m1.pk][0]
        self.assertEqual((row["dials"], row["avg_talk"], row["will_complete"], row["campaign"]), (2, 120, 1, "approved"))
        self.assertEqual(len(d["trend"]), 14)
        approved = [c for c in d["campaigns"] if c["key"] == "approved"][0]
        self.assertEqual(approved["waiting"], 2)      # A1 was spoken to today, so A2 and A3 are left
        self.assertNotIn("recovered", t)

    def test_agent_scorecard_drill_down_and_targets_are_audited(self):
        _s, a = self.make_attempts()
        MarketingCall.objects.create(agent=self.m1, lead=self.ap1, attempt=a, outcome="not_interested", called_at=a.started_at)
        d = self.get(self.mh, f"agents/{self.m1.pk}").json()
        self.assertEqual(d["calls"][0]["outcome"], "not_interested")
        self.assertEqual(self.get(self.mh, "calls?outcome=not_interested").json()["count"], 1)
        self.assertEqual(self.get(self.mh, "calls?campaign=application").json()["count"], 0)
        r = self.api(self.mh).put(f"/api/marketing/agents/{self.m1.pk}/target", {"dials": 60, "talks": 20}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(TargetSetting.objects.get(agent=self.m1).talks, 20)
        self.assertTrue(AuditLog.objects.filter(action="mkt_target_changed").exists())
        self.assertEqual(self.api(self.m1).put(f"/api/marketing/agents/{self.m1.pk}/target", {"dials": 1, "talks": 1}, format="json").status_code, 403)

    def test_live_board_shows_each_agent_and_the_lead_on_the_line(self):
        self.start()
        self.live("9111111111", "c-1", "answered")
        self.get(self.m1, "me/session")
        board = {r["name"]: r for r in services.live_board()}
        self.assertEqual(board["Mkt One"]["state"], "on_call")
        self.assertEqual(board["Mkt One"]["application_id"], "A1")
        self.assertEqual(board["Mkt One"]["campaign"], "approved")
        self.assertEqual(board["Mkt Two"]["state"], "offline")

    def test_live_board_shows_ringing_before_the_customer_answers(self):
        self.start()
        self.live("9111111111", "c-2", "ringing")
        self.get(self.m1, "me/session")
        row = {r["name"]: r for r in services.live_board()}["Mkt One"]
        self.assertEqual((row["state"], row["application_id"]), ("ringing", "A1"))
        self.live("9111111111", "c-2", "answered")
        self.get(self.m1, "me/session")
        self.assertEqual({r["name"]: r for r in services.live_board()}["Mkt One"]["state"], "on_call")

    def test_live_board_shows_how_long_a_free_agent_has_waited(self):
        self.start()
        self.get(self.m1, "me/session")
        row = {r["name"]: r for r in services.live_board()}["Mkt One"]
        self.assertEqual(row["state"], "available")
        self.assertLess(row["waiting_seconds"], 60)
        DialerSession.objects.filter(user=self.m1, ended_at__isnull=True).update(started_at=timezone.now() - timedelta(minutes=10))
        self.get(self.m1, "me/session")
        row = {r["name"]: r for r in services.live_board()}["Mkt One"]
        self.assertGreaterEqual(row["waiting_seconds"], 590)

    def test_ringing_now_lists_customers_smartflo_is_ringing_without_an_agent(self):
        from django.core.cache import cache
        cache.delete("mkt-ringing")
        self.start()
        self.fake.live = {"data": [{"call_id": "r-1", "customer_number": "9222222222", "state": "Waiting in Queue", "source": None, "call_time": "00:00:07"},
                                   {"call_id": "r-2", "customer_number": "9111111111", "state": "Answered", "source": "Extension-0707000001"},
                                   {"call_id": "r-3", "customer_number": "9000000000", "state": "Waiting in Queue", "source": None}]}
        d = self.get(self.mh, "ringing").json()
        self.assertEqual([(r["application_id"], r["customer_name"], r["campaign"], r["seconds"]) for r in d["ringing"]], [("A2", "Ravi Kumar", "approved", 7)])
        self.assertEqual(self.get(self.m1, "ringing").status_code, 403)

    def test_ringing_now_ignores_a_campaign_nobody_is_signed_in_to(self):
        """Another team's campaign can ring a number that is also one of ours; only a running campaign with an agent can be Marketing's call."""
        from django.core.cache import cache
        cache.delete("mkt-ringing")
        self.fake.live = {"data": [{"call_id": "r-1", "customer_number": "9222222222", "state": "Waiting in Queue", "source": None}]}
        self.assertEqual(self.get(self.mh, "ringing").json(), {"ringing": []})

    def test_ringing_now_is_empty_when_nobody_is_ringing(self):
        from django.core.cache import cache
        cache.delete("mkt-ringing")
        self.fake.live = {"data": []}
        self.assertEqual(self.get(self.mh, "ringing").json(), {"ringing": []})

    def test_unanswered_calls_count_as_dials_but_not_as_connected(self):
        from marketing.models import UnansweredCall
        now = timezone.now()
        UnansweredCall.objects.create(call_id="u-1", campaign="approved", agent=self.m1, number_last4="1111", status="missed", at=now)
        UnansweredCall.objects.create(call_id="u-2", campaign="approved", agent=None, number_last4="2222", status="missed", at=now)
        self.start()
        self.live("9111111111", "c-1", "answered")
        self.get(self.m1, "me/session")
        nums = services.agent_numbers(services.day_start(), now + timedelta(minutes=1))
        t = services.totals(nums)
        self.assertEqual((t["dials"], t["connected"], t["connect_rate"]), (3, 1, 33))
        self.assertEqual(nums[self.m1.pk]["dials"], 2)            # the answered call and the missed one Smartflo named him for
        self.assertEqual(nums[0]["dials"], 1)                       # a missed call with no agent named
        self.assertEqual(services.trend(1, now + timedelta(minutes=1))[-1]["dials"], 3)

    def test_a_call_seen_on_the_agents_screen_is_not_counted_twice(self):
        from marketing.models import UnansweredCall
        self.start()
        self.live("9111111111", "c-1", "answered")
        self.get(self.m1, "me/session")
        UnansweredCall.objects.create(call_id="c-1", campaign="approved", agent=self.m1, number_last4="1111", status="missed", at=timezone.now())
        t = services.totals(services.agent_numbers(services.day_start(), timezone.now() + timedelta(minutes=1)))
        self.assertEqual(t["dials"], 1)


class RecordsTests(MarketingBase):
    def record(self, call_id, campaign, status, number="9222222222", agent="Extension-0707000001", time="10:00:00"):
        return {"call_id": call_id, "date": timezone.localtime().strftime("%Y-%m-%d"), "time": time, "status": status, "direction": "outbound",
                "client_number": number, "dialer_call_details": {"campaign_name": campaign}, "missed_agents": [{"name": "x", "number": agent}] if status != "answered" else [],
                "agent_number": None}

    def test_pull_keeps_only_unanswered_calls_of_the_marketing_campaigns(self):
        from marketing import records
        from marketing.models import UnansweredCall
        recs = [self.record("a", "CRM Mkt Approved", "missed"), self.record("b", "CRM Mkt Approved", "answered"),
                self.record("c", "Outbound Repeat", "missed"), self.record("d", "CRM Mkt Push to Deal", "dropped", number="9333333333", agent="")]
        client = mock.Mock()
        client.call_records.return_value = {"count": 4, "results": recs}
        out = records.pull(client, timezone.now() - timedelta(hours=2))
        self.assertEqual(out, {"read": 4, "kept": 2, "cases": 0, "closed": 0})
        a = UnansweredCall.objects.get(call_id="a")
        self.assertEqual((a.campaign, a.agent_id, a.lead_id, a.number_last4), ("approved", self.m1.pk, self.ap2.pk, "2222"))
        d = UnansweredCall.objects.get(call_id="d")
        self.assertEqual((d.campaign, d.agent_id, d.status), ("application", None, "dropped"))
        records.pull(client, timezone.now() - timedelta(hours=2))      # again: no duplicates
        self.assertEqual(UnansweredCall.objects.count(), 2)

    def test_pull_reads_every_page(self):
        from marketing import records
        page1 = {"count": 201, "results": [self.record(f"p{i}", "Outbound Repeat", "missed") for i in range(200)]}
        page2 = {"count": 201, "results": [self.record("last", "CRM Mkt Approved", "missed")]}
        client = mock.Mock()
        client.call_records.side_effect = [page1, page2]
        self.assertEqual(records.pull(client, timezone.now() - timedelta(hours=1)), {"read": 201, "kept": 1, "cases": 0, "closed": 0})

    def test_a_failed_chunk_does_not_lose_the_others(self):
        from dialer.smartflo import SmartfloError
        from marketing import records
        from marketing.models import UnansweredCall
        ok = {"count": 1, "results": [self.record("k1", "CRM Mkt Approved", "missed")]}
        client = mock.Mock()
        client.call_records.side_effect = [SmartfloError("timed out"), ok]
        now = timezone.now()
        out = records.pull_range(client, now - timedelta(hours=12), now, chunk_hours=6)
        self.assertEqual((out["read"], out["kept"], len(out["failed"])), (1, 1, 1))
        self.assertTrue(UnansweredCall.objects.filter(call_id="k1").exists())


class CampaignTests(MarketingBase):
    def test_head_pauses_and_starts_a_campaign_and_it_is_audited(self):
        r = self.api(self.mh).put("/api/marketing/campaigns/approved", {"active": False}, format="json")
        self.assertEqual((r.status_code, r.json()["running"]), (200, False))
        self.assertTrue(AuditLog.objects.filter(action="mkt_campaign_changed", detail="paused").exists())
        self.assertTrue(Campaign.objects.get(pk=self.camp2.pk).active)          # the other campaign is untouched
        Campaign.objects.filter(pk=self.camp.pk).update(smartflo_list_id="")
        r = self.api(self.mh).put("/api/marketing/campaigns/approved", {"active": True}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.api(self.mh).put("/api/marketing/campaigns/nope", {"active": True}, format="json").status_code, 404)

    def test_caller_id_is_kept_per_campaign_and_used_when_creating_it_in_smartflo(self):
        self.api(self.mh).put("/api/marketing/campaigns/approved", {"caller_id": "1400123456"}, format="json")
        self.api(self.mh).put("/api/marketing/campaigns/application", {"caller_id": "1400123456"}, format="json")
        self.camp.refresh_from_db()
        self.assertEqual(self.camp.caller_id, "1400123456")
        from dialer import setup
        client = mock.Mock()
        client.list_my_numbers.return_value = {"data": [{"id": 7, "did": "911400123456"}, {"id": 8, "did": "911600322818"}]}
        with override_settings(SMARTFLO_CALLER_ID="1600322818", SMARTFLO_CALLER_DID_ID=""):
            self.assertEqual(setup.caller_did_id(client, "1400123456"), "7")
            self.assertEqual(setup.caller_did_id(client), "8")

    def test_refresh_puts_new_leads_in_that_campaigns_list(self):
        r = self.post(self.mh, "campaigns/approved/refresh")
        self.assertEqual(r.json()["sent"], 3)
        self.assertEqual(self.post(self.mh, "campaigns/application/refresh").json()["sent"], 2)

    def test_routing_demo_names_the_free_agents_of_each_campaign_and_dials_nothing(self):
        self.start()
        self.start(self.m2)
        self.get(self.m1, "me/session")
        self.get(self.m2, "me/session")
        d = {c["key"]: c for c in self.get(self.mh, "campaigns/routing").json()["campaigns"]}
        self.assertEqual(d["approved"]["free_agents"], ["Mkt One"])
        self.assertEqual(d["application"]["free_agents"], ["Mkt Two"])
        self.assertEqual([n["application_id"] for n in d["approved"]["next"]], ["A1", "A3", "A2"])
        self.assertNotIn("click_to_call", self.fake.names())


class ProvisionTests(MarketingBase):
    def test_smartflo_names_stay_within_its_25_character_limit(self):
        from dialer import setup
        for key in services.KEYS:
            self.assertLessEqual(len(setup.clean_name(services.campaign(key).label, "CRM", setup.SMARTFLO_NAME_MAX)), 25)
            self.assertLessEqual(len(setup.clean_name(services.campaign(key).label, "CRM")), 25)

    def test_a_marketing_campaign_is_made_in_smartflo_with_its_own_caller_id_and_only_marketing_agents(self):
        from dialer.tests.test_setup import Account
        acct = Account()
        acct.users = [{"id": 601, "name": "Asha", "agent": {"id": "0606000001"}, "login_id": "asha@smartflo.test"},      # a Collections agent
                      {"id": 701, "name": "Mkt One", "agent": {"id": "0707000001"}, "login_id": "m1@smartflo.test"}]
        acct.list_my_numbers = lambda: [{"id": "11", "did": "+911600322818"}, {"id": "22", "did": "+911400123456"}]
        DialerProfile.objects.create(user=self.a1, smartflo_email="asha@smartflo.test", agent_number="0606000001")
        Campaign.objects.filter(pk=self.camp2.pk).update(smartflo_campaign_id="", smartflo_list_id="", active=False, caller_id="1400123456")
        admin = User.objects.create_user("ad@x.com", "pw", name="Ad", mobile="919000000009", role="admin")
        with mock.patch.object(dv, "get_client", return_value=acct), mock.patch("dialer.setup.provision_outcomes", return_value={"list_id": "55", "steps": []}), \
                mock.patch("dialer.setup.outcome_list_id", return_value="55"):
            r = self.api(admin).post("/api/dialer/smartflo/campaign/marketing_application", {}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        body = [c for c in acct.calls if c[0] == "create_campaign"][0][1]
        self.assertEqual(body["agent"], [701])                              # only the Marketing agent
        self.assertEqual(body["outbound_caller_id"], ["22"])               # the campaign's own number, not the server-wide one
        self.camp2.refresh_from_db()
        self.assertTrue(self.camp2.configured)
