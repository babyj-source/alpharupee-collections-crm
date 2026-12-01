from datetime import timedelta
from decimal import Decimal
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
from loans.models import CallAccess, Loan
from loans.tests.test_workflow import Base
from marketing import agent as mkt_agent
from marketing import services
from marketing.models import AgentStatus, MarketingCall, TargetSetting
from messaging.models import MessageLog
from payments.models import PaymentLink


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
        self.camp = services.campaign()
        Campaign.objects.filter(pk=self.camp.pk).update(smartflo_campaign_id="901", smartflo_list_id="902", active=True)
        self.camp.refresh_from_db()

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
        for path in ("overview", "customers", "agents", "campaign", "calls"):
            self.assertEqual(self.get(self.m1, path).status_code, 403, path)
        self.assertEqual(self.get(self.mh, "me/status").status_code, 403)        # the Head has no calling screen
        self.assertEqual(self.get(self.mh, "overview").status_code, 200)

    def test_marketing_agent_cannot_reveal_a_number_but_the_head_can_and_it_is_logged(self):
        CallAccess.objects.create(user=self.m1, loan=self.l1, expires_at=timezone.now() + timedelta(hours=1))
        self.assertEqual(self.api(self.m1).post(f"/api/loans/{self.l1.pk}/mobile", {"which": "borrower"}, format="json").status_code, 403)
        r = self.api(self.mh).post(f"/api/loans/{self.l1.pk}/mobile", {"which": "borrower"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(AuditLog.objects.filter(action="mobile_revealed", user=self.mh).exists())

    def test_users_can_be_made_with_the_marketing_roles(self):
        admin = User.objects.create_user("ad@x.com", "pw", name="Ad", mobile="919000000009", role="admin")
        r = self.api(admin).post("/api/users", {"email": "new@x.com", "name": "New", "mobile": "9876543299", "role": "mkt_agent"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["user"]["role"], "mkt_agent")


class CustomerTests(MarketingBase):
    def test_head_sees_every_overdue_customer_with_masked_numbers(self):
        r = self.get(self.mh, "customers").json()
        accts = sorted(x["account_id"] for x in r["results"])
        self.assertEqual(accts, ["L1", "L2"])             # L3 owes nothing, L4 is closed
        self.assertNotIn("9111111111", str(r))
        self.assertNotIn("crm_status", r["results"][0])    # Collections' working fields are not shown
        self.assertEqual(self.get(self.mh, "customers?dpd_min=30").json()["count"], 1)
        self.assertEqual(self.get(self.mh, "customers?q=asha").json()["count"], 1)

    def test_detail_shows_marketing_history_and_the_download_is_logged(self):
        MarketingCall.objects.create(agent=self.m1, loan=self.l1, outcome="promise", called_at=timezone.now(), promise_date=timezone.localdate(), promise_amount=100)
        d = self.get(self.mh, f"customers/{self.l1.pk}").json()
        self.assertEqual(d["calls"][0]["outcome"], "promise")
        r = self.get(self.mh, "customers/export.csv")
        self.assertEqual(r.status_code, 200)
        self.assertIn("L1", r.content.decode())
        self.assertNotIn("9111111111", r.content.decode())
        self.assertTrue(AuditLog.objects.filter(action="mkt_list_downloaded").exists())


class PoolTests(MarketingBase):
    def accounts(self):
        return sorted(services.pool(self.camp).values_list("account_id", flat=True))

    def test_every_overdue_customer_is_in_one_shared_pool_whoever_they_are_allocated_to(self):
        self.assertEqual(self.accounts(), ["L1", "L2"])

    def test_three_attempts_a_day_across_both_teams_and_spoken_customers_drop_out(self):
        s = DialerSession.objects.create(user=self.a1, campaign=Campaign.objects.get(key="dpd1_7"), token_enc="x", token_expires_at=timezone.now() + timedelta(hours=1))
        for i in range(3):
            DialAttempt.objects.create(session=s, loan=self.l1, call_id=f"k{i}", started_at=timezone.now())
        self.assertEqual(self.accounts(), ["L2"])
        DialAttempt.objects.create(session=s, loan=self.l2, call_id="k9", started_at=timezone.now(), connected_at=timezone.now())
        self.assertEqual(self.accounts(), [])

    def test_marketing_outcome_and_wrong_number_take_a_customer_out(self):
        MarketingCall.objects.create(agent=self.m1, loan=self.l1, outcome="refuses", called_at=timezone.now())
        MarketingCall.objects.create(agent=self.m1, loan=self.l2, outcome="no_answer", called_at=timezone.now())
        self.assertEqual(self.accounts(), ["L2"])           # no answer does not close a customer, refusing does

    def test_push_sends_each_customer_once_a_day_longest_overdue_first(self):
        sent, total, error = services.push_pool(self.camp, self.fake, by=self.mh)
        self.assertEqual((sent, total, error), (2, 2, ""))
        rows = [c for c in self.fake.calls if c[0] == "bulk_add_leads"][0][2]
        self.assertEqual([r["field_2"] for r in rows], ["L2", "L1"])
        self.assertEqual(services.push_pool(self.camp, self.fake)[0], 0)

    def test_collections_screens_do_not_list_the_marketing_campaign(self):
        r = self.api(self.head).get("/api/dialer/pools").json()
        self.assertNotIn("marketing", [p["key"] for p in r["pools"]])
        r = self.api(self.a1).post("/api/dialer/session/start", {"campaign": "marketing", "smartflo_password": "x"}, format="json")
        self.assertEqual(r.status_code, 400)


class AgentFlowTests(MarketingBase):
    def test_start_signs_in_to_the_one_campaign_and_fills_the_shared_list_once(self):
        r = self.start()
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["push"]["sent"], 2)
        self.assertIn(("session_create", "agent-token", "901"), self.fake.calls)
        self.assertEqual(AgentStatus.objects.filter(agent=self.m1, state="available", ended_at__isnull=True).count(), 1)
        self.start(self.m2)
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "bulk_add_leads"]), 1)    # the second agent does not send it again

    def test_start_is_refused_while_the_campaign_is_paused(self):
        Campaign.objects.filter(pk=self.camp.pk).update(active=False)
        r = self.start()
        self.assertEqual(r.status_code, 400)
        self.assertIn("not running", r.json()["detail"])

    def test_whoever_is_free_gets_the_call_and_the_customer_opens(self):
        self.start()
        self.live("9222222222", "c-7", "answered")
        d = self.get(self.m1, "me/session").json()
        self.assertEqual(d["call"]["phase"], "connected")
        self.assertEqual(d["current"]["account_id"], "L2")      # a customer allocated to Collections' other agent: still opens for this agent
        self.assertNotIn("crm_status", d["current"])
        self.assertTrue(CallAccess.objects.filter(user=self.m1, loan=self.l2).exists())

    def test_outcome_is_saved_in_marketing_records_only_and_smartflo_is_told(self):
        DialerSession_ = DialerSession
        self.start()
        self.live("9111111111", "c-1", "answered")
        self.get(self.m1, "me/session")
        self.fake.live = {"data": []}
        self.get(self.m1, "me/session")                           # the call has ended
        with mock.patch.object(dv, "_status_id", return_value="55"):
            r = self.post(self.m1, "me/outcome", {"loan": self.l1.pk, "outcome": "promise", "promise_date": str(self.day(2)), "promise_amount": "100"})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["released"], r.json())
        c = MarketingCall.objects.get(loan=self.l1, outcome="promise")
        self.assertEqual((c.agent, c.promise_amount), (self.m1, Decimal("100.00")))
        self.assertIn("disposition", self.fake.names())
        self.l1.refresh_from_db()
        self.assertEqual((self.l1.crm_status, self.l1.last_disposition), ("new", ""))      # Collections' fields untouched
        from loans.models import Activity, Ptp
        self.assertFalse(Ptp.objects.filter(loan=self.l1).exists())
        self.assertFalse(Activity.objects.filter(loan=self.l1, kind="disposition").exists())

    def test_a_promise_needs_a_date_within_a_week_and_an_amount(self):
        self.start()
        self.live("9111111111", "c-1", "answered")
        self.get(self.m1, "me/session")
        for body in ({"promise_amount": "100"}, {"promise_date": str(self.day(2))}, {"promise_date": str(self.day(9)), "promise_amount": "100"}):
            r = self.post(self.m1, "me/outcome", {"loan": self.l1.pk, "outcome": "promise", **body})
            self.assertEqual(r.status_code, 400, body)

    def test_an_agent_cannot_write_an_outcome_for_a_customer_not_on_their_line(self):
        self.start()
        r = self.post(self.m1, "me/outcome", {"loan": self.l2.pk, "outcome": "refuses"})
        self.assertEqual(r.status_code, 404)

    def test_an_unanswered_call_is_logged_as_no_answer_by_itself(self):
        self.start()
        self.live("9111111111", "c-1", "ringing")
        self.get(self.m1, "me/session")
        self.fake.live = {"data": []}
        self.get(self.m1, "me/session")
        c = MarketingCall.objects.get(loan=self.l1)
        self.assertEqual(c.outcome, "no_answer")
        self.assertTrue(c.note.startswith("Automatic"))
        self.assertEqual(self.l1.__class__.objects.get(pk=self.l1.pk).last_disposition, "")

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


class MessagingTests(MarketingBase):
    def test_marketing_head_can_preview_and_agent_only_for_the_customer_on_the_line(self):
        self.assertEqual(self.api(self.mh).get(f"/api/messaging/preview?loan={self.l1.pk}").status_code, 200)
        self.assertEqual(self.api(self.m1).get(f"/api/messaging/preview?loan={self.l1.pk}").status_code, 404)
        CallAccess.objects.create(user=self.m1, loan=self.l1, expires_at=timezone.now() + timedelta(hours=1))
        self.assertEqual(self.api(self.m1).get(f"/api/messaging/preview?loan={self.l1.pk}").status_code, 200)

    def test_bulk_send_reports_refusals_and_logs_the_send(self):
        from messaging.service import SendRefused
        def fake_send(loan, user, template_key=None, **kw):
            if loan.pk == self.l2.pk:
                raise SendRefused("This borrower has already had 2 SMS today. Try again tomorrow.")
            return MessageLog.objects.create(loan=loan, channel="sms", template_key="t", state="sent", sent_by=user)
        with mock.patch("marketing.views.send_sms_for_loan", fake_send):
            r = self.post(self.mh, "messages/bulk", {"channel": "sms", "loan_ids": [self.l1.pk, self.l2.pk]})
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual((d["sent"], d["refused_count"]), (1, 1))
        self.assertIn("already had 2 SMS", d["refused"][0]["reason"])
        self.assertTrue(AuditLog.objects.filter(action="mkt_bulk_sent").exists())
        self.assertEqual(self.post(self.m1, "messages/bulk", {"channel": "sms", "loan_ids": [self.l1.pk]}).status_code, 403)
        self.assertEqual(self.post(self.mh, "messages/bulk", {"channel": "sms", "loan_ids": list(range(1, 202))}).status_code, 400)


class NumbersTests(MarketingBase):
    def make_attempts(self):
        s = DialerSession.objects.create(user=self.m1, campaign=self.camp, token_enc="x", token_expires_at=timezone.now() + timedelta(hours=1))
        now = timezone.now()
        a = DialAttempt.objects.create(session=s, loan=self.l1, call_id="1", started_at=now - timedelta(minutes=10), connected_at=now - timedelta(minutes=9),
                                       ended_at=now - timedelta(minutes=7), state="ended")
        DialAttempt.objects.create(session=s, loan=self.l2, call_id="2", started_at=now - timedelta(minutes=5), state="ended", ended_at=now - timedelta(minutes=4))
        return s, a

    def test_dials_connect_rate_talk_time_and_promises(self):
        _s, a = self.make_attempts()
        MarketingCall.objects.create(agent=self.m1, loan=self.l1, attempt=a, outcome="promise", called_at=a.started_at, promise_date=self.day(1), promise_amount=100)
        d = self.get(self.mh, "overview").json()
        t = d["totals"]
        self.assertEqual((t["dials"], t["connected"], t["connect_rate"], t["promises"], t["talk_seconds"]), (2, 1, 50, 1, 120))
        row = [x for x in d["agents"] if x["id"] == self.m1.pk][0]
        self.assertEqual((row["dials"], row["avg_talk"], row["promise_amount"]), (2, 120, 100.0))
        self.assertEqual(len(d["trend"]), 14)
        self.assertEqual(d["campaign"]["waiting"], 1)      # L1 was spoken to today, so only L2 is left

    def test_a_payment_within_three_days_of_a_spoken_call_or_a_sent_link_is_credited(self):
        now = timezone.now()
        MarketingCall.objects.create(agent=self.m1, loan=self.l1, outcome="promise", called_at=now - timedelta(days=2))
        m = MessageLog.objects.create(loan=self.l2, channel="sms", template_key="t", state="sent", sent_by=self.m2)
        MessageLog.objects.filter(pk=m.pk).update(created_at=now - timedelta(minutes=30))
        PaymentLink.objects.create(loan=self.l1, merchant_txn="T1", amount=100, payment_url="https://p/1", state="paid", paid_at=now)
        PaymentLink.objects.create(loan=self.l2, merchant_txn="T2", amount=400, payment_url="https://p/2", state="paid", paid_at=now)
        PaymentLink.objects.create(loan=self.l3, merchant_txn="T3", amount=50, payment_url="https://p/3", state="paid", paid_at=now)      # nobody from Marketing touched it
        got = {p["loan"]: (p["agent"], p["via"]) for p in services.attributed_payments(now - timedelta(hours=1), now + timedelta(hours=1))}
        self.assertEqual(got, {self.l1.pk: (self.m1.pk, "call"), self.l2.pk: (self.m2.pk, "link")})
        MarketingCall.objects.filter(loan=self.l1).update(called_at=now - timedelta(days=5))
        self.assertNotIn(self.l1.pk, {p["loan"] for p in services.attributed_payments(now - timedelta(hours=1), now + timedelta(hours=1))})
        t = services.totals(services.agent_numbers(now - timedelta(hours=1), now + timedelta(hours=1)))
        self.assertEqual((t["recovered"], t["links"], t["paid_links"], t["link_to_paid"]), (400.0, 1, 1, 100))

    def test_agent_scorecard_drill_down_and_targets_are_audited(self):
        _s, a = self.make_attempts()
        MarketingCall.objects.create(agent=self.m1, loan=self.l1, attempt=a, outcome="refuses", called_at=a.started_at)
        d = self.get(self.mh, f"agents/{self.m1.pk}").json()
        self.assertEqual(d["calls"][0]["outcome"], "refuses")
        self.assertEqual(self.get(self.mh, f"calls?outcome=refuses").json()["count"], 1)
        r = self.api(self.mh).put(f"/api/marketing/agents/{self.m1.pk}/target", {"dials": 60, "recovered": "12000"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(TargetSetting.objects.get(agent=self.m1).dials, 60)
        self.assertTrue(AuditLog.objects.filter(action="mkt_target_changed").exists())
        self.assertEqual(self.api(self.m1).put(f"/api/marketing/agents/{self.m1.pk}/target", {"dials": 1, "recovered": "1"}, format="json").status_code, 403)

    def test_live_board_shows_each_agent(self):
        self.start()
        self.live("9111111111", "c-1", "answered")
        self.get(self.m1, "me/session")
        board = {r["name"]: r for r in services.live_board()}
        self.assertEqual(board["Mkt One"]["state"], "on_call")
        self.assertEqual(board["Mkt One"]["account_id"], "L1")
        self.assertEqual(board["Mkt Two"]["state"], "offline")


class CampaignTests(MarketingBase):
    def test_head_pauses_and_starts_and_it_is_audited(self):
        r = self.api(self.mh).put("/api/marketing/campaign", {"active": False}, format="json")
        self.assertEqual((r.status_code, r.json()["running"]), (200, False))
        self.assertTrue(AuditLog.objects.filter(action="mkt_campaign_changed", detail="paused").exists())
        Campaign.objects.filter(pk=self.camp.pk).update(smartflo_list_id="")
        r = self.api(self.mh).put("/api/marketing/campaign", {"active": True}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_caller_id_is_kept_per_campaign_and_used_when_creating_it_in_smartflo(self):
        self.api(self.mh).put("/api/marketing/campaign", {"caller_id": "1400123456"}, format="json")
        self.camp.refresh_from_db()
        self.assertEqual(self.camp.caller_id, "1400123456")
        from dialer import setup
        client = mock.Mock()
        client.list_my_numbers.return_value = {"data": [{"id": 7, "did": "911400123456"}, {"id": 8, "did": "911600322818"}]}
        with override_settings(SMARTFLO_CALLER_ID="1600322818", SMARTFLO_CALLER_DID_ID=""):
            self.assertEqual(setup.caller_did_id(client, "1400123456"), "7")
            self.assertEqual(setup.caller_did_id(client), "8")

    def test_refresh_puts_new_customers_in_the_list(self):
        r = self.post(self.mh, "campaign/refresh")
        self.assertEqual(r.json()["sent"], 2)

    def test_routing_demo_names_the_free_agents_and_dials_nothing(self):
        self.start()
        self.start(self.m2)
        self.get(self.m1, "me/session")
        self.get(self.m2, "me/session")
        d = self.get(self.mh, "campaign/routing").json()
        self.assertEqual(sorted(d["free_agents"]), ["Mkt One", "Mkt Two"])
        self.assertEqual(len(d["next"]), 2)
        self.assertNotIn("click_to_call", self.fake.names())


class ProvisionTests(MarketingBase):
    def test_the_marketing_campaign_is_made_in_smartflo_with_its_own_caller_id_and_only_marketing_agents(self):
        from dialer.tests.test_setup import Account
        acct = Account()
        acct.users = [{"id": 601, "name": "Asha", "agent": {"id": "0606000001"}, "login_id": "asha@smartflo.test"},      # a Collections agent
                      {"id": 701, "name": "Mkt One", "agent": {"id": "0707000001"}, "login_id": "m1@smartflo.test"}]
        acct.list_my_numbers = lambda: [{"id": "11", "did": "+911600322818"}, {"id": "22", "did": "+911400123456"}]
        DialerProfile.objects.create(user=self.a1, smartflo_email="asha@smartflo.test", agent_number="0606000001")
        Campaign.objects.filter(pk=self.camp.pk).update(smartflo_campaign_id="", smartflo_list_id="", active=False, caller_id="1400123456")
        self.camp.refresh_from_db()
        admin = User.objects.create_user("ad@x.com", "pw", name="Ad", mobile="919000000009", role="admin")
        with mock.patch.object(dv, "get_client", return_value=acct), mock.patch("dialer.setup.provision_outcomes", return_value={"list_id": "55", "steps": []}), \
                mock.patch("dialer.setup.outcome_list_id", return_value="55"):
            r = self.api(admin).post("/api/dialer/smartflo/campaign/marketing", {}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        body = [c for c in acct.calls if c[0] == "create_campaign"][0][1]
        self.assertEqual(body["agent"], [701])                              # only the Marketing agent
        self.assertEqual(body["outbound_caller_id"], ["22"])               # the campaign's own number, not the server-wide one
        self.camp.refresh_from_db()
        self.assertTrue(self.camp.configured)
