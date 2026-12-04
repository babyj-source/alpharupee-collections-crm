"""Marketing's customers now come from the LOS (read-only MongoDB, database pmsdb): applications the customer started and stopped.

Campaign 1 "approved": approved by the rules engine (stage PROCESSING, status BRE_APPROVED) but the customer has not accepted the offer,
verified the bank, set up the mandate or signed. Campaign 2 "application" (Push to Deal): still in the application journey (stage
APPLICATION, status Active) and not past PAN/Aadhaar, selfie or application details.

Only the fields listed in PROJECTION are ever read. Nothing is written to the LOS."""
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone as dt_timezone

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from loans.models import ACTIVE_Q, Loan
from loans.phones import normalise_mobile

from .models import LosLead

APPLICATION = ("APPLICATION", "Active")
APPROVED = ("PROCESSING", "BRE_APPROVED")

# What the agent sees as "why this customer was called".
REASONS = {
    "pan": "PAN step not done",
    "aadhaar": "Aadhaar not done",
    "selfie": "Selfie not done",
    "details": "Application details not filled",
    "details_done": "Details filled, application not moved on",
    "offer": "Approved, has not accepted the offer",
    "bank": "Offer accepted, bank verification not done",
    "mandate": "Bank done, mandate (auto-debit) not completed",
    "esign": "E-sign not completed",
    "missed": "Answered the dialler, no agent was free",
    "repeat": "Loan closed, invite to apply again",
}
CAMPAIGN_OF = {r: "application" for r in ("pan", "aadhaar", "selfie", "details", "details_done")}
CAMPAIGN_OF.update({r: "approved" for r in ("offer", "bank", "mandate", "esign")})

# The only fields read from entity_data (name and mobile come from the PAN step's own record).
PROJECTION = {
    "entityTypeValue": 1, "stage": 1, "status": 1, "updatedDate": 1,
    "widgetMetadata.pan.widgetStatus": 1, "widgetMetadata.aadhaar.widgetStatus": 1, "widgetMetadata.livecapture.widgetStatus": 1,
    "widgetMetadata.basicInformation.widgetStatus": 1, "widgetMetadata.alrpLoanDetails.widgetStatus": 1,
    "widgetMetadata.alrpBankAccount.widgetStatus": 1, "mandateRegistrationDetails.status": 1,
    "data.pan.data.mobileNumber": 1, "data.pan.data.nameAsOnCard": 1,
    # The offer terms (loan amount, rate, period, product): no personal data.
    "data.alrpLoanDetails.sanctioned_amount.value": 1, "data.alrpLoanDetails.proposed_amount.value": 1, "data.alrpLoanDetails.interest.value": 1,
    "data.alrpLoanDetails.interest_unit.value": 1, "data.alrpLoanDetails.tenure.value": 1, "data.alrpLoanDetails.tenure_unit.value": 1,
    "data.alrpLoanDetails.product_id.value": 1,
    # Once the customer has accepted, the same terms are held one level down (in the LOS data.alrpLoanDetails.alrpLoanDetails.loanDetails).
    "data.alrpLoanDetails.alrpLoanDetails.loanDetails.sanctioned_amount.value": 1, "data.alrpLoanDetails.alrpLoanDetails.loanDetails.proposed_amount.value": 1,
    "data.alrpLoanDetails.alrpLoanDetails.loanDetails.interest.value": 1, "data.alrpLoanDetails.alrpLoanDetails.loanDetails.interest_unit.value": 1,
    "data.alrpLoanDetails.alrpLoanDetails.loanDetails.tenure.value": 1, "data.alrpLoanDetails.alrpLoanDetails.loanDetails.tenure_unit.value": 1,
    "data.alrpLoanDetails.alrpLoanDetails.loanDetails.product_id.value": 1,
}

# The Push to Deal segment a stopped application falls in (D, E, F as in the Push to Deal prototype) and its priority tier. The applications that
# stopped before the offer have no segment letter or tier in the prototype.
SEGMENTS = {
    "offer": ("D", "Offer Not Accepted", "Hot"),
    "bank": ("E", "Accepted, Mandate/E-Sign Pending", "Hottest"),
    "mandate": ("E", "Accepted, Mandate/E-Sign Pending", "Hottest"),
    "esign": ("E", "Accepted, Mandate/E-Sign Pending", "Hottest"),
    "missed": ("P1", "Missed callback (sales)", "P1"),
    "repeat": ("P5", "Repeat (closed loan)", "P5"),
}
# The LOS does not keep named events, only the application's state, so the last event is worked out from the step the customer stopped at.
EVENTS = {
    "pan": "pan_abandoned", "aadhaar": "aadhaar_abandoned", "selfie": "selfie_abandoned", "details": "application_details_abandoned",
    "details_done": "application_details_completed", "offer": "loan_offer_displayed", "bank": "disbursement_bank_entry_abandoned",
    "mandate": "mandate_esign_abandoned", "esign": "mandate_esign_abandoned",
    "missed": "customer_answered_no_agent", "repeat": "loan_closed",
}
LOS_CAMPAIGNS = ("approved", "application")         # the campaigns whose customers come from the LOS; sync_los touches only these
BATCH = 500


def _done(doc, widget):
    return ((((doc.get("widgetMetadata") or {}).get(widget)) or {}).get("widgetStatus")) == "COMPLETED"


def classify(doc, esign=None):
    """(reason, campaign) for an application that stopped, or None when it is not Marketing's to call (still moving, rejected, signed and waiting
    to be disbursed ...). `esign` is the latest e-sign status for the application: None (no record), UPLOADED, SIGNED or FAILED."""
    pair = (doc.get("stage"), doc.get("status"))
    if pair == APPLICATION:
        if not _done(doc, "pan"):
            reason = "pan"
        elif not _done(doc, "aadhaar"):
            reason = "aadhaar"
        elif not _done(doc, "livecapture"):
            reason = "selfie"
        elif not _done(doc, "basicInformation"):
            reason = "details"
        else:
            reason = "details_done"
        return reason, CAMPAIGN_OF[reason]
    if pair == APPROVED:
        if not _done(doc, "alrpLoanDetails"):
            reason = "offer"
        elif not _done(doc, "alrpBankAccount"):
            reason = "bank"
        elif esign == "SIGNED":
            return None                     # the customer has done everything; the loan is waiting to be disbursed
        elif esign in ("UPLOADED", "FAILED"):
            reason = "esign"
        else:
            mandate = (doc.get("mandateRegistrationDetails") or {}).get("status")
            reason = "esign" if mandate == "REGISTERED" else "mandate"
        return reason, CAMPAIGN_OF[reason]
    return None


def _num(v):
    try:
        out = Decimal(str(v).strip())
    except (InvalidOperation, ValueError):
        return None
    return out if out.is_finite() and out >= 0 else None


def _value(doc, key):
    """The offer term `key` of an application: from the accepted offer (data.alrpLoanDetails.alrpLoanDetails.loanDetails) when there is one,
    otherwise from the offer as first made (data.alrpLoanDetails). None when neither has it."""
    loan = ((doc.get("data") or {}).get("alrpLoanDetails")) or {}
    for place in ((((loan.get("alrpLoanDetails")) or {}).get("loanDetails")) or {}, loan):
        v = ((place.get(key)) or {}).get("value")
        if v not in (None, ""):
            return v
    return None


def offer_of(doc):
    """The offer terms the LOS holds for an application (all None / blank when it has no offer yet): amount, product, rate, rate unit, days."""
    amount = _num(_value(doc, "sanctioned_amount"))
    if not amount:
        amount = _num(_value(doc, "proposed_amount"))
    rate = _num(_value(doc, "interest"))
    unit = str(_value(doc, "interest_unit") or "").strip().lower()
    days = _num(_value(doc, "tenure"))
    if str(_value(doc, "tenure_unit") or "day").strip().lower() != "day":
        days = None                         # only day-based tenures are known; anything else is left blank rather than guessed
    return dict(offer_amount=amount or None, offer_product=str(_value(doc, "product_id") or "").strip()[:10],
                roi_rate=rate, roi_unit=unit if unit in ("day", "year") else "", tenure_days=int(days) if days else None)


def repayment(amount, rate, unit, days):
    """What the customer repays after `days`: the amount plus simple interest. None when any term is missing."""
    if not (amount and rate is not None and unit in ("day", "year") and days):
        return None
    per_day = Decimal(rate) / 100 / (1 if unit == "day" else 365)
    return (Decimal(amount) * (1 + per_day * days)).quantize(Decimal("1"))


def _aware(dt):
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=dt_timezone.utc)


def window(now=None):
    """(oldest, newest) last-activity times a customer may have to be in a list."""
    now = now or timezone.now()
    return now - timedelta(days=settings.LOS_RECENT_DAYS), now - timedelta(minutes=settings.LOS_WAIT_MINUTES)


def candidates(db, now=None):
    """Applications in a stopped stage, last touched inside the window (the filter is also applied here, so a test double needs none)."""
    oldest, newest = window(now)
    flt = {"$or": [{"stage": s, "status": t} for s, t in (APPLICATION, APPROVED)], "isDeleted": {"$ne": True},
           "updatedDate": {"$gte": oldest.astimezone(dt_timezone.utc).replace(tzinfo=None), "$lte": newest.astimezone(dt_timezone.utc).replace(tzinfo=None)}}
    for d in db["entity_data"].find(flt, PROJECTION):
        when = _aware(d.get("updatedDate"))
        if when is None or not (oldest <= when <= newest) or (d.get("stage"), d.get("status")) not in (APPLICATION, APPROVED):
            continue
        yield d


def esign_status(db, ids):
    """{application id: latest e-sign status} for the given applications (the newest record wins)."""
    rows = defaultdict(list)
    ids = list(ids)
    for i in range(0, len(ids), BATCH):
        for r in db["entity_eSign"].find({"entityValue": {"$in": ids[i:i + BATCH]}}, {"entityValue": 1, "status": 1, "createdAt": 1}):
            rows[r.get("entityValue")].append(r)
    return {k: max(v, key=lambda r: r.get("createdAt") or datetime.min).get("status") for k, v in rows.items()}


def active_loan_mobiles():
    """Mobile numbers (normalised) of customers who hold an active loan with us: Collections owns them, Marketing does not call them."""
    out = set()
    for a, b in Loan.objects.filter(ACTIVE_Q).values_list("borrower_mobile", "alt_mobile"):
        out.update(m for m in (normalise_mobile(a), normalise_mobile(b)) if m)
    return out


def sync(db=None, now=None, dry_run=False):
    """Bring LosLead in line with the LOS. Returns counts only: {"scanned", "eligible": {(campaign, reason): n}, "skipped": {why: n}, "left": n}."""
    now = now or timezone.now()
    if db is None:
        from loans.los_mongo import client
        db = client(settings.LOS_MONGO_URI)[settings.LOS_MONGO_DB]
    docs = list(candidates(db, now))
    approved_ids = [d["entityTypeValue"] for d in docs if (d.get("stage"), d.get("status")) == APPROVED and d.get("entityTypeValue")]
    signed = esign_status(db, approved_ids)
    holders = active_loan_mobiles()
    eligible, skipped, rows = Counter(), Counter(), {}
    for d in docs:
        app_id = d.get("entityTypeValue")
        got = classify(d, signed.get(app_id))
        if not app_id or got is None:
            skipped["waiting_to_disburse" if got is None and app_id else "unclassified"] += 1
            continue
        pan = (((d.get("data") or {}).get("pan") or {}).get("data")) or {}
        mobile = normalise_mobile(pan.get("mobileNumber"))
        if not mobile:
            skipped["no_mobile"] += 1
            continue
        if mobile in holders:
            skipped["active_loan"] += 1
            continue
        reason, campaign = got
        eligible[(campaign, reason)] += 1
        rows[app_id] = dict(application_id=app_id, campaign=campaign, reason=reason, name=str(pan.get("nameAsOnCard") or "").strip().title()[:120],
                            mobile=mobile, stage=d["stage"], status=d["status"], last_activity=_aware(d["updatedDate"]), in_pool=True, **offer_of(d))
    own = LosLead.objects.filter(campaign__in=LOS_CAMPAIGNS, in_pool=True)
    left = own.exclude(application_id__in=list(rows)).count()
    if not dry_run:
        objs = [LosLead(**r) for r in rows.values()]
        for i in range(0, len(objs), BATCH):
            LosLead.objects.bulk_create(objs[i:i + BATCH], update_conflicts=True, unique_fields=["application_id"],
                                        update_fields=["campaign", "reason", "name", "mobile", "stage", "status", "last_activity", "in_pool",
                                                       "offer_amount", "offer_product", "roi_rate", "roi_unit", "tenure_days"])
        own.exclude(application_id__in=list(rows)).update(in_pool=False)
    return {"scanned": len(docs), "eligible": dict(eligible), "skipped": dict(skipped), "left": left}
