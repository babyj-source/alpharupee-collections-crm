"""Marketing's customer pool, its shared Smartflo list, and the numbers the Head's dashboards show."""
from collections import defaultdict
from datetime import datetime, time, timedelta

from django.conf import settings
from django.db.models import Count, Q
from django.utils import timezone

from accounts.models import Role, User
from dialer.models import Campaign, CampaignPush, DialAttempt, DialerSession, PushedLead
from dialer.pools import campaign_loans, lead_pairs
from dialer.smartflo import SmartfloError
from loans.models import Loan
from messaging.models import MessageLog, WhatsappMessage
from payments.models import PaymentLink

from .models import AgentStatus, MarketingCall

KEY = "marketing"
LABEL = "Marketing Overdue"
ATTRIBUTION_DAYS = 3                       # a payment within this many days of a spoken call or a sent link is credited to Marketing (proposed rule)
MAX_ATTEMPTS_PER_DAY = int(getattr(settings, "MARKETING_MAX_ATTEMPTS_PER_DAY", 3))   # across Collections and Marketing together
LINK_CAP_PER_DAY = 2                       # payment links to one customer in a day, all teams (the messaging layer enforces it)
CHUNK = 500
TEAM_ROLES = [Role.MKT_HEAD, Role.MKT_AGENT]

# The campaign's customer rules. Marketing works every overdue customer: nothing is held back for a promise or call-back by default.
DEFAULT_RULES = {"dpd_min": 1, "dpd_max": None, "min_overdue": 0, "product_code": "", "hold_promises": False, "hold_callbacks": False}


def campaign():
    """The one Marketing campaign (made the first time it is asked for)."""
    c = Campaign.objects.filter(key=KEY).first()
    if c is None:
        c = Campaign.objects.create(key=KEY, team="marketing", custom=True, label=LABEL, rules=dict(DEFAULT_RULES), sort=900, active=False)
    return c


def day_start(day=None):
    day = day or timezone.localdate()
    return timezone.make_aware(datetime.combine(day, time.min))


def marketing_users():
    return User.objects.filter(role__in=TEAM_ROLES)


def marketing_agents(active=True):
    qs = User.objects.filter(role=Role.MKT_AGENT)
    return qs.filter(is_active=True) if active else qs


# ------------------------------------------------------------------------------------------------ the pool
def pool(camp, now=None):
    """Customers the Marketing campaign may ring right now: the campaign's rules, minus anybody already rung the most times a day allows
    (counted over both teams), anybody spoken to today by either team, and anybody Marketing has already dealt with today or found to be a
    wrong number this week."""
    now = now or timezone.now()
    start = day_start(timezone.localtime(now).date())
    qs = campaign_loans(camp, now)
    today = DialAttempt.objects.filter(started_at__gte=start)
    over_cap = today.values("loan_id").annotate(n=Count("id")).filter(n__gte=MAX_ATTEMPTS_PER_DAY).values("loan_id")
    talked = today.filter(connected_at__isnull=False).values("loan_id")
    done = MarketingCall.objects.filter(called_at__gte=start).exclude(outcome="no_answer").values("loan_id")
    wrong = MarketingCall.objects.filter(outcome="wrong_number", called_at__gte=start - timedelta(days=7)).values("loan_id")
    return qs.exclude(pk__in=over_cap).exclude(pk__in=talked).exclude(pk__in=done).exclude(pk__in=wrong)


def push_pool(camp, client, by=None):
    """Send today's pool to the campaign's one shared Smartflo list, skipping customers already sent today. Longest overdue first.
    Returns (sent, total, error). Stops at the first Smartflo error; what was sent stays recorded."""
    today = timezone.localdate()
    done = PushedLead.objects.filter(campaign=camp, pushed_on=today).values("loan_id")
    pairs = lead_pairs(pool(camp).exclude(pk__in=done))
    sent, error = 0, ""
    try:
        for i in range(0, len(pairs), CHUNK):
            chunk = pairs[i:i + CHUNK]
            client.bulk_add_leads(camp.smartflo_list_id, [row for _pk, row in chunk])
            PushedLead.objects.bulk_create([PushedLead(campaign=camp, loan_id=pk, pushed_on=today, user=None) for pk, _row in chunk], ignore_conflicts=True)
            sent += len(chunk)
    except SmartfloError as exc:
        error = str(exc)[:200]
    if pairs:
        CampaignPush.objects.create(campaign=camp, by=by, leads=sent, ok=not error, error=error)
    if sent:
        camp.last_pushed_at, camp.last_pushed_count = timezone.now(), sent
        camp.save(update_fields=["last_pushed_at", "last_pushed_count"])
    return sent, len(pairs), error


# ------------------------------------------------------------------------------------------------ periods
def period_range(period, now=None):
    """(start, end, label) for today, the last 7 days, or this month so far."""
    now = now or timezone.now()
    today = timezone.localtime(now).date()
    if period == "week":
        return day_start(today - timedelta(days=6)), now, "Last 7 days"
    if period == "month":
        return day_start(today.replace(day=1)), now, "This month"
    return day_start(today), now, "Today"


# ------------------------------------------------------------------------------------------------ numbers
def _seconds(att, now):
    if not att.connected_at:
        return 0
    end = att.ended_at or att.last_seen_at or now
    return max(0, int((end - att.connected_at).total_seconds()))


def _marketing_attempts(start, end):
    return DialAttempt.objects.filter(session__campaign__team="marketing", started_at__gte=start, started_at__lte=end).select_related("session")


def _message_rows(start, end):
    """(loan id, sender id, when) for each message Marketing sent in the range: SMS and WhatsApp templates that went out."""
    sms = MessageLog.objects.filter(sent_by__role__in=TEAM_ROLES, state="sent", created_at__gte=start, created_at__lte=end)
    wa = WhatsappMessage.objects.filter(sent_by__role__in=TEAM_ROLES, direction="out", created_at__gte=start, created_at__lte=end).exclude(state="failed")
    rows = [(m.loan_id, m.sent_by_id, m.created_at, "sms") for m in sms]
    rows += [(m.loan_id, m.sent_by_id, m.created_at, "whatsapp") for m in wa if m.loan_id]
    return rows


def attributed_payments(start, end):
    """Payments in the range that Marketing may take credit for: a paid link whose customer was spoken to by Marketing, or sent a Marketing
    link, in the ATTRIBUTION_DAYS before the payment. Credited to the agent with the latest such touch. Returns
    [{"loan": id, "agent": id, "amount": Decimal, "via": "call" | "link", "paid_at": dt}]."""
    paid = list(PaymentLink.objects.filter(state="paid", paid_at__gte=start, paid_at__lte=end))
    if not paid:
        return []
    window = timedelta(days=ATTRIBUTION_DAYS)
    loans = {p.loan_id for p in paid}
    earliest = min(p.paid_at for p in paid) - window
    touches = defaultdict(list)       # loan -> [(when, agent, via)]
    for c in MarketingCall.objects.filter(loan_id__in=loans, called_at__gte=earliest, outcome__in=["promise", "paid_today", "link_requested", "call_back", "refuses", "dispute", "not_interested"]):
        touches[c.loan_id].append((c.called_at, c.agent_id, "call"))
    for loan_id, agent_id, when, _ch in _message_rows(earliest, end):
        if loan_id in loans:
            touches[loan_id].append((when, agent_id, "link"))
    out = []
    for p in paid:
        hits = [t for t in touches.get(p.loan_id, []) if p.paid_at - window <= t[0] <= p.paid_at]
        if hits:
            when, agent_id, via = max(hits, key=lambda t: t[0])
            out.append({"loan": p.loan_id, "agent": agent_id, "amount": p.amount, "via": via, "paid_at": p.paid_at})
    return out


def _available_seconds(start, end, now):
    """agent id -> {"available": s, "break": s} from the status rows overlapping the range."""
    out = defaultdict(lambda: {"available": 0, "break": 0})
    for r in AgentStatus.objects.filter(started_at__lte=end).filter(Q(ended_at__isnull=True) | Q(ended_at__gte=start)):
        a, b = max(r.started_at, start), min(r.ended_at or now, end)
        if b > a:
            out[r.agent_id][r.state] += int((b - a).total_seconds())
    return out


def agent_numbers(start, end, now=None):
    """Per-agent numbers for the range, keyed by agent id. Every number can be traced to rows the drill-down screens list."""
    now = now or timezone.now()
    nums = defaultdict(lambda: {"dials": 0, "connected": 0, "talk_seconds": 0, "promises": 0, "promise_amount": 0, "links": 0, "paid_links": 0,
                                "recovered": 0, "available_seconds": 0, "break_seconds": 0, "outcomes": 0})
    for att in _marketing_attempts(start, end):
        n = nums[att.session.user_id]
        n["dials"] += 1
        if att.connected_at:
            n["connected"] += 1
            n["talk_seconds"] += _seconds(att, now)
    for c in MarketingCall.objects.filter(called_at__gte=start, called_at__lte=end):
        n = nums[c.agent_id]
        n["outcomes"] += 1
        if c.outcome == "promise":
            n["promises"] += 1
            n["promise_amount"] += float(c.promise_amount or 0)
    sent_to = defaultdict(set)
    for loan_id, agent_id, _when, _ch in _message_rows(start, end):
        nums[agent_id]["links"] += 1
        sent_to[agent_id].add(loan_id)
    for p in attributed_payments(start, end):
        n = nums[p["agent"]]
        n["recovered"] += float(p["amount"])
        if p["via"] == "link":
            n["paid_links"] += 1
    for agent_id, secs in _available_seconds(start, end, now).items():
        nums[agent_id]["available_seconds"] = secs["available"]
        nums[agent_id]["break_seconds"] = secs["break"]
    return nums


def totals(nums):
    t = defaultdict(float)
    for n in nums.values():
        for k, v in n.items():
            t[k] += v
    t["connect_rate"] = round(100 * t["connected"] / t["dials"]) if t["dials"] else 0
    t["link_to_paid"] = round(100 * t["paid_links"] / t["links"]) if t["links"] else 0
    t["avg_talk"] = int(t["talk_seconds"] / t["connected"]) if t["connected"] else 0
    return dict(t)


def trend(days=14, now=None):
    """Per day for the last `days` days: dials, connected, promises, links, recovered."""
    now = now or timezone.now()
    today = timezone.localtime(now).date()
    first = today - timedelta(days=days - 1)
    start = day_start(first)
    rows = {first + timedelta(days=i): {"dials": 0, "connected": 0, "promises": 0, "links": 0, "recovered": 0.0} for i in range(days)}
    for att in _marketing_attempts(start, now):
        d = timezone.localtime(att.started_at).date()
        if d in rows:
            rows[d]["dials"] += 1
            rows[d]["connected"] += 1 if att.connected_at else 0
    for c in MarketingCall.objects.filter(called_at__gte=start, outcome="promise"):
        d = timezone.localtime(c.called_at).date()
        if d in rows:
            rows[d]["promises"] += 1
    for _loan, _agent, when, _ch in _message_rows(start, now):
        d = timezone.localtime(when).date()
        if d in rows:
            rows[d]["links"] += 1
    for p in attributed_payments(start, now):
        d = timezone.localtime(p["paid_at"]).date()
        if d in rows:
            rows[d]["recovered"] += float(p["amount"])
    return [{"date": d, **v} for d, v in sorted(rows.items())]


# ------------------------------------------------------------------------------------------------ live board
IDLE_SECONDS = 30


def live_board(now=None):
    """Every active Marketing agent: offline, on a break, on a call or free, with the customer on the line. Built from what the CRM already
    holds (sessions and the agents' screens), so it makes no call to Smartflo."""
    now = now or timezone.now()
    sessions = {s.user_id: s for s in DialerSession.objects.filter(campaign__team="marketing", ended_at__isnull=True, token_expires_at__gt=now)
                .select_related("last_loan")}
    start = day_start()
    todays = {a: n for a, n in DialAttempt.objects.filter(session__campaign__team="marketing", started_at__gte=start)
              .values_list("session__user_id").annotate(n=Count("id"))}
    rows = []
    for u in marketing_agents().order_by("name"):
        s = sessions.get(u.pk)
        if s is None:
            state = "offline"
        elif s.paused_at:
            state = "break"
        else:
            seen = bool(s.last_seen_at and (now - s.last_seen_at).total_seconds() <= IDLE_SECONDS)
            state = "on_call" if (seen and s.on_call) else "available" if seen else "idle"
        on = state == "on_call" and s.last_loan
        rows.append({"id": u.pk, "name": u.name, "state": state, "since": (s.paused_at or s.started_at) if s else None,
                     "account_id": s.last_loan.account_id if on else "", "borrower_name": s.last_loan.borrower_name if on else "",
                     "dials_today": todays.get(u.pk, 0)})
    return rows
