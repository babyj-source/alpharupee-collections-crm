"""A second Smartflo account (the 8065 number): the Head moves a campaign between the accounts and picks the outgoing number; agents sign in with
their login for the account the campaign dials from; each account has its own token, outcome ids and Smartflo campaign ids."""
from unittest import mock

from django.test import override_settings

from dialer import accounts, views
from dialer.models import AccountLogin, AgentRoute, Campaign, CampaignSlot, DialerSession, DispositionMap, PushedLead, SmartfloSetting
from dialer.setup import provision_agent_route
from dialer.smartflo import SmartfloClient
from dialer.tests.test_dialer import ON, DialerBase, FakeSmartflo
from dialer.tests.test_setup import Account

TWO = override_settings(SMARTFLO_CALLER_ID="1600322818", SMARTFLO_ALT_API_TOKEN="alt-token", SMARTFLO_ALT_CALLER_ID="8065882198")


class AltNumbers(Account):
    """The second account's own numbers and agents."""

    def __init__(self):
        super().__init__()
        self.users = [{"id": 601, "name": "Asha", "agent": {"id": "0806100001"}, "login_id": "ASHA-8065@smartflo.test"}]

    def list_my_numbers(self):
        return [{"id": "700001", "name": "dialer", "alias": "0806000001", "did": "+918065882198"},
                {"id": "700002", "name": "spare", "alias": "0806000002", "did": "+918065000111"}]


@ON
@TWO
class AccountSwitchTests(DialerBase):
    def setUp(self):
        super().setUp()
        self.fakes = {"main": Account(), "alt": AltNumbers()}
        self.asked = []

        def get_client(account="main"):
            self.asked.append(account)
            return self.fakes[account]
        p = mock.patch.object(views, "get_client", side_effect=get_client)
        p.start()
        self.addCleanup(p.stop)
        AccountLogin.objects.create(user=self.a1, account="alt", login_id="asha-8065@smartflo.test", agent_number="0806100001")

    def put(self, user, key, body):
        return self.api(user).put(f"/api/dialer/campaigns/{key}/dialling", body, format="json")

    def test_pools_list_the_accounts_and_each_campaign_shows_where_it_dials_from(self):
        r = self.api(self.head).get("/api/dialer/pools").json()
        self.assertEqual([a["key"] for a in r["accounts"]], ["main", "alt"])
        row = next(p for p in r["pools"] if p["key"] == "dpd1_7")
        self.assertEqual((row["account"], row["caller_id"], row["caller_id_own"]), ("main", "1600322818", ""))

    @override_settings(SMARTFLO_ALT_API_TOKEN="")
    def test_the_second_account_is_hidden_until_its_token_is_set(self):
        self.assertEqual([a["key"] for a in self.api(self.head).get("/api/dialer/pools").json()["accounts"]], ["main"])
        r = self.put(self.head, "dpd1_7", {"account": "alt"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Campaign.objects.get(key="dpd1_7").account, "main")

    def test_switching_moves_the_campaign_to_the_other_accounts_ids_and_back(self):
        PushedLead.objects.create(campaign=Campaign.objects.get(key="dpd1_7"), loan=self.l1, pushed_on=self.day(0), user=self.a1)
        r = self.put(self.head, "dpd1_7", {"account": "alt"})
        self.assertEqual(r.status_code, 200, r.content)
        camp = Campaign.objects.get(key="dpd1_7")
        self.assertEqual((camp.account, camp.smartflo_campaign_id, camp.smartflo_list_id, camp.active), ("alt", "", "", False))
        self.assertIn("switched off", r.json()["note"])
        self.assertEqual(CampaignSlot.objects.get(campaign=camp, account="main").smartflo_campaign_id, "111")
        self.assertFalse(PushedLead.objects.filter(campaign=camp).exists())          # today's customers go again to the new account's list
        self.assertEqual(self.api(self.head).get("/api/dialer/pools").json()["pools"][1]["account"], "alt")
        # ids typed for the second account, then back to the first: each account keeps its own
        self.assertEqual(self.api(self.head).put("/api/dialer/campaigns/dpd1_7", {"smartflo_campaign_id": "333", "smartflo_list_id": "444", "active": True},
                                                  format="json").status_code, 200)
        self.assertEqual(self.put(self.head, "dpd1_7", {"account": "main"}).status_code, 200)
        camp.refresh_from_db()
        self.assertEqual((camp.account, camp.smartflo_campaign_id, camp.smartflo_list_id), ("main", "111", "222"))
        self.assertEqual(CampaignSlot.objects.get(campaign=camp, account="alt").smartflo_campaign_id, "333")

    def test_switching_is_refused_while_an_agent_is_signed_in(self):
        self.assertEqual(self.start(self.a2).status_code, 200)
        r = self.put(self.head, "dpd1_7", {"account": "alt"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("signed in", r.json()["detail"])
        self.assertEqual(Campaign.objects.get(key="dpd1_7").account, "main")

    def test_an_agent_cannot_switch_the_account(self):
        self.assertEqual(self.put(self.a1, "dpd1_7", {"account": "alt"}).status_code, 403)

    def test_numbers_come_from_the_chosen_account(self):
        got = self.api(self.head).get("/api/dialer/numbers?account=alt").json()
        self.assertEqual([n["number"] for n in got["numbers"]], ["918065882198", "918065000111"])
        self.assertEqual(got["default"], "8065882198")
        self.assertEqual(self.api(self.head).get("/api/dialer/numbers?account=main").json()["numbers"][0]["number"], "911600322818")
        self.assertEqual(self.api(self.a1).get("/api/dialer/numbers").status_code, 403)

    def test_choosing_a_number_checks_it_and_tells_smartflo(self):
        r = self.put(self.head, "dpd1_7", {"caller_id": "1600322818"})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(Campaign.objects.get(key="dpd1_7").caller_id, "1600322818")
        sent = [c for c in self.fakes["main"].calls if c[0] == "update_campaign"]
        self.assertEqual(sent, [("update_campaign", "111", {"outbound_caller_id": ["546294"]})])
        bad = self.put(self.head, "dpd1_7", {"caller_id": "9999999999"})
        self.assertEqual(bad.status_code, 400)
        self.assertIn("not found in Smartflo's number list", bad.json()["detail"])
        self.assertEqual(Campaign.objects.get(key="dpd1_7").caller_id, "1600322818")     # nothing changed

    def test_switching_the_account_drops_the_old_accounts_number_and_checks_the_new_default(self):
        Campaign.objects.filter(key="dpd1_7").update(caller_id="1600322818")
        self.assertEqual(self.put(self.head, "dpd1_7", {"account": "alt", "caller_id": "8065882198"}).status_code, 200)
        camp = Campaign.objects.get(key="dpd1_7")
        self.assertEqual((camp.account, camp.caller_id), ("alt", "8065882198"))
        self.assertEqual(self.put(self.head, "dpd1_7", {"account": "main"}).status_code, 200)
        self.assertEqual(Campaign.objects.get(key="dpd1_7").caller_id, "")     # the 8065 number does not exist on the 1600 account

    def test_the_agent_signs_in_with_the_login_of_the_campaigns_account(self):
        self.put(self.head, "dpd1_7", {"account": "alt"})
        self.api(self.head).put("/api/dialer/campaigns/dpd1_7", {"smartflo_campaign_id": "333", "smartflo_list_id": "444", "active": True}, format="json")
        r = self.start(self.a1)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn(("agent_login", "asha-8065@smartflo.test"), self.fakes["alt"].calls)
        self.assertNotIn("agent_login", self.fakes["main"].names())
        self.assertIn(("session_create", "agent-token", "333"), self.fakes["alt"].calls)
        self.assertEqual(DialerSession.objects.get(user=self.a1, ended_at=None).campaign.account, "alt")
        # leads were sent to the second account's list
        self.assertTrue(any(c[0] == "bulk_add_leads" and c[1] == "444" for c in self.fakes["alt"].calls))
        self.assertFalse(any(c[0] == "bulk_add_leads" for c in self.fakes["main"].calls))

    def test_an_agent_without_the_second_login_is_told_which_login_is_missing(self):
        self.put(self.head, "dpd1_7", {"account": "alt"})
        self.api(self.head).put("/api/dialer/campaigns/dpd1_7", {"smartflo_campaign_id": "333", "smartflo_list_id": "444", "active": True}, format="json")
        r = self.start(self.a2)                       # Ravi has only the main login
        self.assertEqual(r.status_code, 400)
        self.assertIn("8065882198 account", r.json()["detail"])
        self.assertEqual(self.fakes["alt"].names(), [])
        st = self.api(self.a2).get("/api/dialer/status").json()
        self.assertEqual(st["agent_ready_by_account"], {"main": True, "alt": False})
        self.assertEqual(self.api(self.a1).get("/api/dialer/status").json()["agent_ready_by_account"], {"main": True, "alt": True})

    def test_admin_saves_the_second_login_per_agent_and_main_is_untouched(self):
        r = self.api(self.admin).put(f"/api/dialer/agents/{self.a2.pk}", {"account": "alt", "smartflo_email": "ravi-8065", "agent_number": "0806100002"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        row = AccountLogin.objects.get(user=self.a2, account="alt")
        self.assertEqual((row.login_id, row.agent_number), ("ravi-8065", "0806100002"))
        self.assertEqual(self.a2.dialer_profile.smartflo_email, "ravi@smartflo.test")
        got = self.api(self.admin).get("/api/dialer/setup?account=alt").json()
        ravi = next(a for a in got["agents"] if a["id"] == self.a2.pk)
        self.assertEqual((ravi["smartflo_email"], ravi["agent_number"]), ("ravi-8065", "0806100002"))
        asha = next(a for a in self.api(self.admin).get("/api/dialer/setup").json()["agents"] if a["id"] == self.a1.pk)
        self.assertEqual(asha["smartflo_email"], "asha@smartflo.test")

    def test_each_account_has_its_own_outcome_list_and_ids(self):
        self.assertEqual(self.post(self.admin, "smartflo/outcomes", {"account": "alt"}).status_code, 200)
        alt_ids = set(DispositionMap.objects.filter(account="alt").exclude(smartflo_status_id="").values_list("smartflo_status_id", flat=True))
        self.assertEqual(len(alt_ids), 11)
        self.assertFalse(DispositionMap.objects.filter(account="main").exclude(smartflo_status_id="").exists())     # main untouched
        self.assertTrue(SmartfloSetting.objects.filter(key="disposition_list_id_alt").exists())
        self.assertFalse(SmartfloSetting.objects.filter(key="disposition_list_id").exists())
        self.assertEqual(views._status_id("ptp_given", "main"), None)
        self.assertTrue(views._status_id("ptp_given", "alt"))

    def test_an_agents_own_campaign_is_made_in_the_campaigns_account(self):
        camp = Campaign.objects.get(key="dpd1_7")
        camp.per_agent = True
        camp.account = "alt"
        camp.save()
        route = provision_agent_route(camp, self.a1, self.fakes["alt"])
        self.assertEqual(route.account, "alt")
        self.assertEqual(self.fakes["main"].names(), [])
        body = next(c[1] for c in self.fakes["alt"].calls if c[0] == "create_campaign")
        self.assertEqual(body["agent"], [601])                                   # the agent matched by the second login id
        self.assertEqual(body["outbound_caller_id"], ["700001"])                  # the second account's default number
        self.assertEqual(views.route_ids(camp, self.a1), (route.smartflo_campaign_id, route.smartflo_list_id))
        camp.account = "main"
        camp.save()
        self.assertEqual(views.route_ids(camp, self.a1), ("111", "222"))          # on the first account there is no route yet: the shared ids

    def test_the_client_uses_the_token_of_its_account(self):
        class Http:
            def request(self, method, url, headers=None, **kw):
                self.headers = headers

                class R:
                    status_code = 200
                    text = "{}"

                    def json(self):
                        return {"access_token": "T"}
                return R()
        for acct, token in (("main", "acct-token"), ("alt", "alt-token")):
            h = Http()
            SmartfloClient(h, account=acct).agent_login("x", "y")
            self.assertEqual(h.headers["Authorization"], token)
        self.assertEqual(accounts.label("alt"), "8065882198 account")
