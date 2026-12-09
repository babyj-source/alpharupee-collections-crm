"""Connectivity per caller ID, from Smartflo's call records.

Every outbound call the dialler placed (Collections and Marketing, on every Smartflo account) is kept as one row without the customer's number:
which number the customer saw (the caller ID), the account, the campaign, whether the CUSTOMER picked up and whether an agent took the call.
The MIS adds these up per caller ID, so a number that customers stop answering (for example one marked as spam) shows up on its own.

Read by `manage.py pull_calls` (every 5 minutes, together with the Marketing records); `pull_calls --days 30` fills the past."""
import re
from datetime import datetime, timedelta

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from . import accounts
from .models import CallStat
from .smartflo import SmartfloError

FMT = "%Y-%m-%d %H:%M:%S"
PAGE = 200
MAX_PAGES = 60
MARKETING_PREFIX = "CRM Mkt"       # Marketing campaigns are made in Smartflo as "CRM Mkt <name>"


def _digits(v):
    return re.sub(r"\D", "", str(v or ""))


def team_of(campaign_name):
    return "marketing" if str(campaign_name or "").startswith(MARKETING_PREFIX) else "collections"


def parse(payload, account):
    """-> (count, rows). One row per call record that has a caller ID and a time."""
    d = payload if isinstance(payload, dict) else {}
    items = d.get("results") if isinstance(d.get("results"), list) else (payload if isinstance(payload, list) else [])
    rows = []
    for it in items:
        if not isinstance(it, dict):
            continue
        dc = it.get("dialer_call_details") if isinstance(it.get("dialer_call_details"), dict) else {}
        flow = [f for f in (it.get("call_flow") or []) if isinstance(f, dict)]
        status = str(it.get("status") or "").lower()
        # The customer picked up when Smartflo marks the Customer step of the call flow Answered (also when no agent was free to take the call).
        picked = status == "answered" or any(f.get("type") == "Customer" and str(f.get("dialst") or "").lower() == "answered" for f in flow)
        try:
            at = timezone.make_aware(datetime.strptime(f"{it.get('date') or ''} {it.get('time') or ''}".strip(), FMT))
        except (ValueError, TypeError):
            at = None
        cid = _digits(it.get("did_number") or it.get("caller_id_num"))[-10:]
        call_id = str(it.get("call_id") or it.get("uuid") or "")
        if not (cid and at and call_id):
            continue
        name = str(dc.get("campaign_name") or "")[:80]
        rows.append({"call_id": call_id[:64], "account": account, "caller_id": cid, "team": team_of(name), "campaign_name": name, "at": at,
                     "status": status[:20], "customer_picked": picked, "agent_answered": status == "answered",
                     "talk_seconds": int(it.get("answered_seconds") or 0) if str(it.get("answered_seconds") or "0").isdigit() else 0})
    count = d.get("count") if isinstance(d.get("count"), int) else len(rows)
    return count, rows


def pull(client, since, until=None):
    """Read the outbound call records from `since` to `until` and save them (safe to read the same calls again). Returns how many were read."""
    until = until or timezone.now()
    seen = 0
    for page in range(1, MAX_PAGES + 1):
        payload = client.call_records(timezone.localtime(since).strftime(FMT), timezone.localtime(until).strftime(FMT), page=page, limit=PAGE, direction="outbound")
        count, rows = parse(payload, getattr(client, "account", accounts.MAIN))
        got = len(rows)
        seen += got
        for r in rows:
            call_id = r.pop("call_id")
            CallStat.objects.update_or_create(call_id=call_id, defaults=r)
        raw = payload.get("results") if isinstance(payload, dict) and isinstance(payload.get("results"), list) else (payload if isinstance(payload, list) else [])
        if not raw or len(raw) < PAGE:
            break
    return seen


def pull_range(client, since, until, chunk_hours=6):
    """`pull` in chunks, oldest first, so one slow read costs one chunk. Returns (calls read, failed chunks [(start, why)])."""
    seen, failed, start = 0, [], since
    while start < until:
        end = min(start + timedelta(hours=chunk_hours), until)
        try:
            seen += pull(client, start, end)
        except SmartfloError as exc:
            failed.append((start, str(exc)[:120]))
        start = end
    return seen, failed


def since_default(account, now=None):
    """Where to start reading for an account: a little before its newest call we hold (a record can appear late), else the start of today."""
    now = now or timezone.now()
    last = CallStat.objects.filter(account=account).order_by("-at").values_list("at", flat=True).first()
    if last:
        return last - timedelta(minutes=30)
    return timezone.make_aware(datetime.combine(timezone.localtime(now).date(), datetime.min.time()))


def _rate(a, b):
    return round(100 * a / b, 1) if b else None


def report(start, today, team=""):
    """Connectivity per caller ID for the period (`start` is the first moment of the first day): totals, per campaign, and per day.
    `team` = "collections", "marketing" or "" for both."""
    qs = CallStat.objects.filter(at__gte=start)
    if team in ("collections", "marketing"):
        qs = qs.filter(team=team)
    agg = dict(dialled=Count("id"), picked=Count("id", filter=Q(customer_picked=True)), agent=Count("id", filter=Q(agent_answered=True)), talk=Sum("talk_seconds"))

    def row(r, **extra):
        return {**extra, "dialled": r["dialled"], "picked": r["picked"], "connect_rate": _rate(r["picked"], r["dialled"]), "agent_answered": r["agent"],
                "agent_rate": _rate(r["agent"], r["dialled"]), "talk_seconds": r["talk"] or 0, "avg_talk_seconds": round((r["talk"] or 0) / r["agent"]) if r["agent"] else 0}

    ids = [row(r, caller_id=r["caller_id"], account=r["account"], account_label=accounts.label(r["account"]))
           for r in qs.values("caller_id", "account").annotate(**agg).order_by("-dialled")]
    camps = [row(r, caller_id=r["caller_id"], campaign=r["campaign_name"] or "(no campaign)")
             for r in qs.values("caller_id", "campaign_name").annotate(**agg).order_by("caller_id", "-dialled")]
    per_day = {}
    for r in qs.annotate(d=TruncDate("at")).values("d", "caller_id").annotate(**agg):
        per_day.setdefault(r["d"], {})[r["caller_id"]] = {"dialled": r["dialled"], "picked": r["picked"], "connect_rate": _rate(r["picked"], r["dialled"])}
    span = min((today - timezone.localtime(start).date()).days + 1, 30)
    daily = []
    for i in range(span):
        d = today - timedelta(days=span - 1 - i)
        daily.append({"date": d, "by_caller_id": per_day.get(d, {})})
    newest = qs.order_by("-at").values_list("at", flat=True).first()
    return {"caller_ids": ids, "by_campaign": camps, "daily": daily, "as_of": newest}
