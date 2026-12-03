from datetime import datetime, timedelta, timezone as dt_timezone

from django.test import override_settings
from django.utils import timezone

from loans.models import Loan
from loans.tests.test_workflow import Base
from marketing import los
from marketing.models import LosLead


def doc(app="A1", stage="APPLICATION", status="Active", done=(), mandate=None, mobile="9876543210", name="asha rao", age_minutes=60):
    ws = {w: {"widgetStatus": "COMPLETED"} for w in done}
    d = {"entityTypeValue": app, "stage": stage, "status": status,
         "updatedDate": (datetime.now(dt_timezone.utc) - timedelta(minutes=age_minutes)).replace(tzinfo=None),
         "widgetMetadata": ws, "data": {"pan": {"data": {"mobileNumber": mobile, "nameAsOnCard": name}}}}
    if mandate:
        d["mandateRegistrationDetails"] = {"status": mandate}
    return d


class FakeColl:
    def __init__(self, docs):
        self.docs = docs

    def find(self, flt=None, proj=None):
        return iter(self.docs)


class FakeDb(dict):
    def __init__(self, data, esign=()):
        super().__init__({"entity_data": FakeColl(data), "entity_eSign": FakeColl(list(esign))})


PAN, AAD, SELFIE, INFO, OFFER, BANK = "pan", "aadhaar", "livecapture", "basicInformation", "alrpLoanDetails", "alrpBankAccount"


class ClassifyTests(Base):
    def test_push_to_deal_steps(self):
        self.assertEqual(los.classify(doc(done=())), ("pan", "application"))
        self.assertEqual(los.classify(doc(done=(PAN,))), ("aadhaar", "application"))
        self.assertEqual(los.classify(doc(done=(PAN, AAD))), ("selfie", "application"))
        self.assertEqual(los.classify(doc(done=(PAN, AAD, SELFIE))), ("details", "application"))
        self.assertEqual(los.classify(doc(done=(PAN, AAD, SELFIE, INFO))), ("details_done", "application"))

    def test_approved_steps(self):
        a = dict(stage="PROCESSING", status="BRE_APPROVED")
        base = (PAN, AAD, SELFIE, INFO)
        self.assertEqual(los.classify(doc(**a, done=base)), ("offer", "approved"))
        self.assertEqual(los.classify(doc(**a, done=base + (OFFER,))), ("bank", "approved"))
        full = base + (OFFER, BANK)
        self.assertEqual(los.classify(doc(**a, done=full)), ("mandate", "approved"))
        self.assertEqual(los.classify(doc(**a, done=full, mandate="PREPARED")), ("mandate", "approved"))
        self.assertEqual(los.classify(doc(**a, done=full, mandate="REGISTERED")), ("esign", "approved"))
        self.assertEqual(los.classify(doc(**a, done=full), "UPLOADED"), ("esign", "approved"))
        self.assertEqual(los.classify(doc(**a, done=full), "FAILED"), ("esign", "approved"))

    def test_signed_and_other_stages_are_not_marketings(self):
        full = (PAN, AAD, SELFIE, INFO, OFFER, BANK)
        self.assertIsNone(los.classify(doc(stage="PROCESSING", status="BRE_APPROVED", done=full), "SIGNED"))
        for stage, status in (("REJECT", "BRE_REJECTED"), ("DISBURSED", "PROCESSING"), ("CLOSED", "CLOSED"), ("APPLICATION", "PROCESSING")):
            self.assertIsNone(los.classify(doc(stage=stage, status=status, done=full)))


@override_settings(LOS_RECENT_DAYS=7, LOS_WAIT_MINUTES=15)
class SyncTests(Base):
    def run_sync(self, data, esign=(), **kw):
        return los.sync(db=FakeDb(data, esign), **kw)

    def test_creates_leads_and_counts(self):
        r = self.run_sync([doc("A1", done=(PAN,)), doc("A2", done=(PAN, AAD)),
                           doc("A3", stage="PROCESSING", status="BRE_APPROVED", done=(PAN, AAD, SELFIE, INFO))])
        self.assertEqual(r["scanned"], 3)
        self.assertEqual(r["eligible"], {("application", "aadhaar"): 1, ("application", "selfie"): 1, ("approved", "offer"): 1})
        a1 = LosLead.objects.get(application_id="A1")
        self.assertEqual((a1.campaign, a1.reason, a1.mobile, a1.name, a1.in_pool), ("application", "aadhaar", "919876543210", "Asha Rao", True))

    def test_dry_run_saves_nothing(self):
        self.run_sync([doc("A1", done=(PAN,))], dry_run=True)
        self.assertEqual(LosLead.objects.count(), 0)

    def test_recent_and_wait_rules(self):
        r = self.run_sync([doc("NEW", done=(PAN,), age_minutes=5), doc("OK", done=(PAN,), age_minutes=30), doc("OLD", done=(PAN,), age_minutes=60 * 24 * 8)])
        self.assertEqual(list(LosLead.objects.values_list("application_id", flat=True)), ["OK"])
        self.assertEqual(r["scanned"], 1)

    def test_skips_active_loan_holders_and_missing_mobiles(self):
        r = self.run_sync([doc("A1", done=(PAN,), mobile="9222222222"),      # L2's borrower: active loan
                           doc("A2", done=(PAN,), mobile=""), doc("A3", done=(PAN,), mobile="9000000001")])
        self.assertEqual(r["skipped"], {"active_loan": 1, "no_mobile": 1})
        self.assertEqual(list(LosLead.objects.values_list("application_id", flat=True)), ["A3"])

    def test_closed_loan_holder_is_not_skipped(self):
        Loan.objects.filter(pk=self.l2.pk).update(operational_status="closed")
        self.run_sync([doc("A1", done=(PAN,), mobile="9222222222")])
        self.assertEqual(LosLead.objects.filter(application_id="A1").count(), 1)

    def test_esign_signed_is_skipped_and_uploaded_is_esign(self):
        a = dict(stage="PROCESSING", status="BRE_APPROVED", done=(PAN, AAD, SELFIE, INFO, OFFER, BANK))
        es = [{"entityValue": "S1", "status": "UPLOADED", "createdAt": datetime(2026, 12, 1)}, {"entityValue": "S1", "status": "SIGNED", "createdAt": datetime(2026, 12, 2)},
              {"entityValue": "U1", "status": "UPLOADED", "createdAt": datetime(2026, 12, 1)}]
        r = self.run_sync([doc("S1", **a, mobile="9000000002"), doc("U1", **a, mobile="9000000003")], esign=es)
        self.assertEqual(r["skipped"], {"waiting_to_disburse": 1})
        self.assertEqual(LosLead.objects.get(application_id="U1").reason, "esign")

    def test_customer_who_moves_on_leaves_the_pool(self):
        self.run_sync([doc("A1", done=(PAN,))])
        r = self.run_sync([doc("A1", stage="REJECT", status="BRE_REJECTED", done=(PAN,))])
        self.assertEqual(r["left"], 1)
        self.assertFalse(LosLead.objects.get(application_id="A1").in_pool)

    def test_step_change_updates_the_same_lead(self):
        self.run_sync([doc("A1", done=(PAN,))])
        self.run_sync([doc("A1", done=(PAN, AAD))])
        self.assertEqual(LosLead.objects.count(), 1)
        self.assertEqual(LosLead.objects.get().reason, "selfie")


class OfferTests(Base):
    def offer_doc(self, **vals):
        d = doc("A9", stage="PROCESSING", status="BRE_APPROVED", done=(PAN, AAD, SELFIE, INFO))
        d["data"]["alrpLoanDetails"] = {k: {"value": v} for k, v in vals.items()}
        return d

    def test_offer_terms_are_read_from_the_loan_details(self):
        o = los.offer_of(self.offer_doc(sanctioned_amount="5000", interest=1.75, interest_unit="DAY", tenure=30, tenure_unit="DAY", product_id="P2"))
        self.assertEqual((int(o["offer_amount"]), o["offer_product"], float(o["roi_rate"]), o["roi_unit"], o["tenure_days"]), (5000, "P2", 1.75, "day", 30))

    def test_the_accepted_offer_below_is_read_and_wins_over_the_first_offer(self):
        d = self.offer_doc(sanctioned_amount="5000", interest=1.75, interest_unit="DAY", tenure=30, tenure_unit="DAY", product_id="P1")
        d["data"]["alrpLoanDetails"]["alrpLoanDetails"] = {"loanDetails": {k: {"value": v} for k, v in dict(
            sanctioned_amount="3000", interest=1, interest_unit="day", tenure=14, tenure_unit="day", product_id="P2").items()}}
        o = los.offer_of(d)
        self.assertEqual((int(o["offer_amount"]), o["offer_product"], float(o["roi_rate"]), o["tenure_days"]), (3000, "P2", 1.0, 14))

    def test_only_the_accepted_offer_present(self):
        d = doc("A8", stage="PROCESSING", status="BRE_APPROVED", done=(PAN, AAD, SELFIE, INFO, OFFER))
        d["data"]["alrpLoanDetails"] = {"alrpLoanDetails": {"loanDetails": {"sanctioned_amount": {"value": "7000"}, "interest": {"value": 1.75},
                                                                              "interest_unit": {"value": "DAY"}, "tenure": {"value": 30}, "tenure_unit": {"value": "DAY"}}}}
        o = los.offer_of(d)
        self.assertEqual((int(o["offer_amount"]), o["roi_unit"], o["tenure_days"]), (7000, "day", 30))

    def test_proposed_amount_is_the_fallback_and_missing_terms_stay_blank(self):
        o = los.offer_of(self.offer_doc(proposed_amount="3000"))
        self.assertEqual((int(o["offer_amount"]), o["roi_rate"], o["roi_unit"], o["tenure_days"], o["offer_product"]), (3000, None, "", None, ""))
        o = los.offer_of(doc())
        self.assertEqual((o["offer_amount"], o["tenure_days"]), (None, None))

    def test_tenure_in_another_unit_or_junk_is_not_guessed(self):
        o = los.offer_of(self.offer_doc(sanctioned_amount="abc", tenure=3, tenure_unit="MONTH"))
        self.assertEqual((o["offer_amount"], o["tenure_days"]), (None, None))

    def test_repayment_is_the_amount_plus_simple_interest(self):
        self.assertEqual(los.repayment(5000, 1.75, "day", 30), 7625)
        self.assertEqual(los.repayment(10000, 36, "year", 73), 10720)
        self.assertIsNone(los.repayment(5000, None, "day", 30))
        self.assertIsNone(los.repayment(5000, 1, "", 30))

    def test_sync_saves_the_offer_on_the_lead(self):
        los.sync(db=FakeDb([self.offer_doc(sanctioned_amount="5000", interest=1, interest_unit="day", tenure=14, tenure_unit="day", product_id="P1")]))
        lead = LosLead.objects.get(application_id="A9")
        self.assertEqual((int(lead.offer_amount), lead.offer_product, lead.roi_unit, lead.tenure_days), (5000, "P1", "day", 14))

    def test_projection_reads_only_offer_terms_not_personal_loan_data(self):
        for key in los.PROJECTION:
            if "alrpLoanDetails" in key and key.startswith("data."):
                self.assertNotIn(".bankAccount", key)
                self.assertTrue(key.endswith(".value"), key)
