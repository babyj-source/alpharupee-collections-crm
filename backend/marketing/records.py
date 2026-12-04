"""Unanswered Marketing calls, from Smartflo's call records (GET /v1/call/records).

A call record names its dialler campaign (dialer_call_details.campaign_name, for example "CRM Mkt Approved"), its status (answered, missed,
dropped) and, for a missed call, the agent whose phone rang (missed_agents). Only the Marketing campaigns' calls that were not answered are kept:
see UnansweredCall. Numbers are never stored in full, only the last four digits."""
import re
from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone

from dialer.models import DialerProfile
from dialer.setup import SMARTFLO_NAME_MAX, clean_name
from dialer.smartflo import last10

from . import services
from .models import LosLead, UnansweredCall

FMT = "%Y-%m-%d %H:%M:%S"
PAGE = 200
MAX_PAGES = 60


def campaign_names():
    """{Smartflo campaign name: campaign key} for the Marketing campaigns, named the way the CRM creates them."""
    return {clean_name(camp.label, "CRM", SMARTFLO_NAME_MAX): key for key, camp in services.campaigns()}


def _digits(text):
    return re.sub(r"\D", "", str(text or ""))


def parse(payload):
    """-> (count, rows). Each row: call_id, at (aware), status, customer_answered, campaign_name, agent_numbers (digits), number (last 10 digits)."""
    d = payload if isinstance(payload, dict) else {}
    items = d.get("results") if isinstance(d.get("results"), list) else (payload if isinstance(payload, list) else [])
    rows = []
    for it in items:
        if not isinstance(it, dict):
            continue
        dc = it.get("dialer_call_details") if isinstance(it.get("dialer_call_details"), dict) else {}
        agents = [_digits(it.get("agent_number")), _digits(it.get("agent_number_with_prefix"))]
        agents += [_digits(m.get("number")) for m in (it.get("missed_agents") or []) if isinstance(m, dict)]
        agents += [_digits(f.get("num")) for f in (it.get("call_flow") or []) if isinstance(f, dict) and f.get("type") == "Agent"]
        try:
            at = timezone.make_aware(datetime.strptime(f"{it.get('date') or ''} {it.get('time') or ''}".strip(), FMT))
        except (ValueError, TypeError):
            at = None
        # The customer picked up when the call flow has a Customer step that Smartflo marks Answered (an agent step follows only if one took the call).
        picked = any(isinstance(f, dict) and f.get("type") == "Customer" and str(f.get("dialst") or "").lower() == "answered" for f in (it.get("call_flow") or []))
        rows.append({"call_id": str(it.get("call_id") or it.get("uuid") or ""), "at": at, "status": str(it.get("status") or "").lower(), "customer_answered": picked,
                     "campaign_name": str(dc.get("campaign_name") or ""), "agent_numbers": [a for a in agents if a],
                     "number": last10(it.get("client_number") or it.get("caller_id_num"))})
    count = d.get("count") if isinstance(d.get("count"), int) else len(rows)
    return count, rows


def agent_by_number():
    """{digits of the agent's Smartflo number: user}."""
    return {_digits(p.agent_number): p.user for p in DialerProfile.objects.select_related("user").exclude(agent_number="") if _digits(p.agent_number)}


def record_case(number, at, source=None):
    """Missed callback: a customer the dialler rang answered, but no agent was free (the call dropped, or the customer hung up while waiting).
    The customer becomes a case in the Missed callback campaign, with the name and offer of the application they were rung about. One case per
    customer for 3 days (the first drop is the case's time); a customer who already holds an active loan is Collections', not Marketing's.
    Safe to run again over the same call. Returns True when a new case was made."""
    from .los import active_loan_mobiles
    from .services import MISSED_LAST_CALL_DAY

    mobile = "91" + number
    if LosLead.objects.filter(campaign="missed", mobile=mobile, last_activity__gt=at - timedelta(days=MISSED_LAST_CALL_DAY)).exists():
        return False                                   # part of an open (or just closed) case
    if mobile in active_loan_mobiles():
        return False
    source = source or LosLead.objects.filter(mobile=mobile).exclude(campaign="missed").order_by("-in_pool", "-last_activity").first()
    copy = {f: getattr(source, f) for f in ("name", "offer_amount", "offer_product", "roi_rate", "roi_unit", "tenure_days")} if source else {}
    _lead, made = LosLead.objects.get_or_create(
        application_id=f"MC{number}{timezone.localtime(at):%y%m%d%H%M}",
        defaults=dict(campaign="missed", reason="missed", mobile=mobile, stage="DIALLER", status="NO_AGENT", last_activity=at, in_pool=True, **copy))
    return made


def close_cases(number, at):
    """A customer an agent has now spoken to (an answered call after the drop): the Missed callback case is over."""
    return LosLead.objects.filter(campaign="missed", mobile="91" + number, in_pool=True, last_activity__lte=at).update(in_pool=False)


def expire_cases(now):
    from .services import MISSED_LAST_CALL_DAY

    return LosLead.objects.filter(campaign="missed", in_pool=True, last_activity__lt=now - timedelta(days=MISSED_LAST_CALL_DAY + 1)).update(in_pool=False)


def pull(client, since, until=None):
    """Read the outbound call records from `since` to `until`, keep the Marketing campaigns' unanswered calls, and turn the calls the customer
    answered but no agent took into Missed callback cases. Returns counts."""
    until = until or timezone.now()
    names, agents = campaign_names(), agent_by_number()
    seen = kept = cases = closed = 0
    for page in range(1, MAX_PAGES + 1):
        payload = client.call_records(timezone.localtime(since).strftime(FMT), timezone.localtime(until).strftime(FMT), page=page, limit=PAGE, direction="outbound")
        count, rows = parse(payload)
        seen += len(rows)
        for r in rows:
            key = names.get(r["campaign_name"])
            if not key or r["at"] is None or not r["call_id"]:
                continue
            if r["status"] == "answered":
                closed += close_cases(r["number"], r["at"]) if r["number"] else 0
                continue
            who = next((agents[a] for a in r["agent_numbers"] if a in agents), None)
            lead = services.match_lead(r["number"], key) if r["number"] else None
            UnansweredCall.objects.update_or_create(call_id=r["call_id"], defaults={
                "campaign": key, "agent": who, "lead": lead, "number_last4": r["number"][-4:], "status": r["status"][:20], "at": r["at"],
                "customer_answered": r["customer_answered"]})
            kept += 1
            if r["customer_answered"] and key != "missed" and r["number"] and record_case(r["number"], r["at"], lead):
                cases += 1
        if not rows or seen >= count or len(rows) < PAGE:
            break
    expire_cases(until)
    return {"read": seen, "kept": kept, "cases": cases, "closed": closed}


def pull_range(client, since, until, chunk_hours=6):
    """`pull` in chunks of `chunk_hours`, oldest first, so one slow or failed read costs one chunk, not the whole range (the account holds every
    team's calls: about 1,400 a day, read 200 at a time). What was read stays saved. Returns counts and the chunks that failed."""
    from dialer.smartflo import SmartfloError

    out = {"read": 0, "kept": 0, "cases": 0, "closed": 0, "failed": []}
    start = since
    while start < until:
        end = min(start + timedelta(hours=chunk_hours), until)
        try:
            r = pull(client, start, end)
            for k in ("read", "kept", "cases", "closed"):
                out[k] += r[k]
        except SmartfloError as exc:
            out["failed"].append((start, str(exc)[:120]))
        start = end
    return out


def since_default(now=None):
    """Where to start reading: a little before the newest call we hold (a record can appear late), else the start of today."""
    now = now or timezone.now()
    last = UnansweredCall.objects.order_by("-at").values_list("at", flat=True).first()
    return (last - timedelta(minutes=30)) if last else services.day_start(timezone.localtime(now).date())
