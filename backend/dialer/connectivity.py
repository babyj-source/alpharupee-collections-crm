"""Connectivity per caller ID, worked out from the CRM's own records (nothing is downloaded from Smartflo for it).

The numbers a customer can see are the ones configured in the CRM: each Smartflo account's default caller ID, and the caller ID the Head chose on a
campaign. Every call the CRM sees on a campaign is stamped with that number (DialAttempt.caller_id). A customer counts as connected when the CRM saw the
call answered. The MIS adds these up per number, so a number that customers stop answering (for example one marked as spam) shows up on its own.
Calls recorded before the number was stamped (blank) belong to the main account's number, the only one then."""
import re
from datetime import timedelta

from django.db.models import Count, DurationField, ExpressionWrapper, F, Q, Sum
from django.db.models.functions import Coalesce, TruncDate

from . import accounts
from .models import Campaign, DialAttempt


def _d(v):
    return re.sub(r"\D", "", str(v or ""))[-10:]


def _rate(a, b):
    return round(100 * a / b, 1) if b else None


def configured(team=""):
    """{caller_id: {"account": key, "campaigns": [labels of the switched-on campaigns that dial from it]}} for every number configured in the CRM."""
    out = {}
    for key in accounts.available():
        cid = _d(accounts.caller_id(key))
        if cid:
            out.setdefault(cid, {"account": key, "campaigns": []})
    camps = Campaign.objects.all()
    if team in ("collections", "marketing"):
        camps = camps.filter(team=team)
    for c in camps:
        cid = accounts.campaign_caller_id(c)
        if cid:
            slot = out.setdefault(cid, {"account": c.account, "campaigns": []})
            if c.active:
                slot["campaigns"].append(c.label)
    return out


def report(start, today, team=""):
    """Connectivity per caller ID for the period (`start` is the first moment of the first day): per number, per campaign and per day.
    `team` = "collections", "marketing" or "" for both. Every configured number is listed, even with no calls yet."""
    fallback = _d(accounts.caller_id(accounts.MAIN))
    qs = DialAttempt.objects.filter(started_at__gte=start)
    if team in ("collections", "marketing"):
        qs = qs.filter(session__campaign__team=team)
    talk = ExpressionWrapper(Coalesce(F("ended_at"), F("last_seen_at")) - F("connected_at"), output_field=DurationField())
    agg = dict(dialled=Count("id"), connected=Count("id", filter=Q(connected_at__isnull=False)),
               talk=Sum(talk, filter=Q(connected_at__isnull=False)))

    def secs(v):
        return max(0, int(v.total_seconds())) if v else 0

    def fold(rows, keys):
        """Add the rows that differ only by a blank caller ID (older calls) into the main number."""
        out = {}
        for r in rows:
            k = tuple(_d(r["caller_id"]) or fallback if f == "caller_id" else r[f] for f in keys)
            o = out.setdefault(k, {"dialled": 0, "connected": 0, "talk": 0, "account": r.get("account")})
            o["dialled"] += r["dialled"]
            o["connected"] += r["connected"]
            o["talk"] += secs(r["talk"])
        return out

    conf = configured(team)
    seen = fold(qs.values("caller_id", "account").annotate(**agg), ["caller_id"])
    ids = []
    for cid in sorted(set(conf) | {k[0] for k in seen}, key=lambda c: (-seen.get((c,), {}).get("dialled", 0), c)):
        o = seen.get((cid,), {"dialled": 0, "connected": 0, "talk": 0, "account": None})
        acct = conf[cid]["account"] if cid in conf else (o["account"] or accounts.MAIN)
        ids.append({"caller_id": cid, "account": acct, "account_label": accounts.label(acct), "configured": cid in conf,
                    "used_by": conf[cid]["campaigns"] if cid in conf else [], "dialled": o["dialled"], "connected": o["connected"],
                    "connect_rate": _rate(o["connected"], o["dialled"]), "avg_talk_seconds": round(o["talk"] / o["connected"]) if o["connected"] else 0})
    by_campaign = []
    for (cid, name), o in sorted(fold(qs.values("caller_id", "session__campaign__label").annotate(**agg).annotate(campaign=F("session__campaign__label")),
                                      ["caller_id", "campaign"]).items(), key=lambda kv: (kv[0][0], -kv[1]["dialled"])):
        by_campaign.append({"caller_id": cid, "campaign": name or "(no campaign)", "dialled": o["dialled"], "connected": o["connected"],
                            "connect_rate": _rate(o["connected"], o["dialled"])})
    per_day = {}
    daily_rows = qs.annotate(d=TruncDate("started_at")).values("d", "caller_id").annotate(**agg)
    for (d, cid), o in fold([{**r, "d": r["d"]} for r in daily_rows], ["d", "caller_id"]).items():
        per_day.setdefault(d, {})[cid] = {"dialled": o["dialled"], "connected": o["connected"], "connect_rate": _rate(o["connected"], o["dialled"])}
    span = min((today - start.date()).days + 1, 30) if hasattr(start, "date") else 30
    daily = []
    for i in range(span):
        d = today - timedelta(days=span - 1 - i)
        daily.append({"date": d, "by_caller_id": per_day.get(d, {})})
    newest = qs.order_by("-started_at").values_list("started_at", flat=True).first()
    return {"caller_ids": ids, "by_campaign": by_campaign, "daily": daily, "as_of": newest}
