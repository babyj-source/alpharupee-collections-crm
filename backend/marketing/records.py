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
from .models import UnansweredCall

FMT = "%Y-%m-%d %H:%M:%S"
PAGE = 200
MAX_PAGES = 60


def campaign_names():
    """{Smartflo campaign name: campaign key} for the Marketing campaigns, named the way the CRM creates them."""
    return {clean_name(camp.label, "CRM", SMARTFLO_NAME_MAX): key for key, camp in services.campaigns()}


def _digits(text):
    return re.sub(r"\D", "", str(text or ""))


def parse(payload):
    """-> (count, rows). Each row: call_id, at (aware), status, campaign_name, agent_numbers (digits), number (last 10 digits)."""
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
        rows.append({"call_id": str(it.get("call_id") or it.get("uuid") or ""), "at": at, "status": str(it.get("status") or "").lower(),
                     "campaign_name": str(dc.get("campaign_name") or ""), "agent_numbers": [a for a in agents if a],
                     "number": last10(it.get("client_number") or it.get("caller_id_num"))})
    count = d.get("count") if isinstance(d.get("count"), int) else len(rows)
    return count, rows


def agent_by_number():
    """{digits of the agent's Smartflo number: user}."""
    return {_digits(p.agent_number): p.user for p in DialerProfile.objects.select_related("user").exclude(agent_number="") if _digits(p.agent_number)}


def pull(client, since, until=None):
    """Read the outbound call records from `since` to `until`, keep the Marketing campaigns' unanswered calls. Returns counts."""
    until = until or timezone.now()
    names, agents = campaign_names(), agent_by_number()
    seen = kept = 0
    for page in range(1, MAX_PAGES + 1):
        payload = client.call_records(timezone.localtime(since).strftime(FMT), timezone.localtime(until).strftime(FMT), page=page, limit=PAGE, direction="outbound")
        count, rows = parse(payload)
        seen += len(rows)
        for r in rows:
            key = names.get(r["campaign_name"])
            if not key or r["at"] is None or not r["call_id"] or r["status"] == "answered":
                continue
            who = next((agents[a] for a in r["agent_numbers"] if a in agents), None)
            lead = services.match_lead(r["number"], key) if r["number"] else None
            UnansweredCall.objects.update_or_create(call_id=r["call_id"], defaults={
                "campaign": key, "agent": who, "lead": lead, "number_last4": r["number"][-4:], "status": r["status"][:20], "at": r["at"]})
            kept += 1
        if not rows or seen >= count or len(rows) < PAGE:
            break
    return {"read": seen, "kept": kept}


def pull_range(client, since, until, chunk_hours=6):
    """`pull` in chunks of `chunk_hours`, oldest first, so one slow or failed read costs one chunk, not the whole range (the account holds every
    team's calls: about 1,400 a day, read 200 at a time). What was read stays saved. Returns counts and the chunks that failed."""
    from dialer.smartflo import SmartfloError

    out = {"read": 0, "kept": 0, "failed": []}
    start = since
    while start < until:
        end = min(start + timedelta(hours=chunk_hours), until)
        try:
            r = pull(client, start, end)
            out["read"] += r["read"]
            out["kept"] += r["kept"]
        except SmartfloError as exc:
            out["failed"].append((start, str(exc)[:120]))
        start = end
    return out


def since_default(now=None):
    """Where to start reading: a little before the newest call we hold (a record can appear late), else the start of today."""
    now = now or timezone.now()
    last = UnansweredCall.objects.order_by("-at").values_list("at", flat=True).first()
    return (last - timedelta(minutes=30)) if last else services.day_start(timezone.localtime(now).date())
