"""Marketing's customers (LOS leads), its two campaigns and their Smartflo lists, and the numbers the Head's dashboards show."""
from collections import defaultdict
from datetime import datetime, time, timedelta

from django.conf import settings
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.utils import timezone

from accounts.models import Role, User
from dialer.models import Campaign, CampaignPush, DialAttempt, DialerSession
from dialer.smartflo import SmartfloError, call_phase, last10, parse_live_calls

from .los import REASONS
from .models import CLOSED, AgentCampaign, AgentStatus, LeadAttempt, LeadPush, LosLead, MarketingCall, UnansweredCall

MAX_ATTEMPTS_PER_DAY = int(getattr(settings, "MARKETING_MAX_ATTEMPTS_PER_DAY", 3))
CHUNK = 500
TEAM_ROLES = [Role.MKT_HEAD, Role.MKT_AGENT]

# Labels stay short: Smartflo refuses a list or campaign name over 25 characters, and the CRM adds "CRM " in front.
# The two campaigns: LosLead.campaign value -> (dialler campaign key, label). The first keeps the key of the earlier single Marketing campaign,
# so a Smartflo campaign already set up for it is reused.
CAMPAIGNS = {"approved": ("marketing", "Mkt Approved"), "application": ("marketing_application", "Mkt Push to Deal")}
KEYS = [k for k in CAMPAIGNS]

# Call order: the customer furthest along the journey first (the closest to finishing). Lower = earlier.
ORDER = {"esign": 0, "mandate": 1, "bank": 2, "offer": 3, "details_done": 0, "details": 1, "selfie": 2, "aadhaar": 3, "pan": 4}


def campaign(key="approved"):
    """The dialler campaign for one of the two Marketing campaigns (made the first time it is asked for)."""
    ckey, label = CAMPAIGNS[key]
    c = Campaign.objects.filter(key=ckey).first()
    if c is None:
        c = Campaign.objects.create(key=ckey, team="marketing", custom=True, label=label, rules={}, sort=900 + KEYS.index(key), active=False)
    elif c.label != label:
        c.label = label
        c.save(update_fields=["label"])
    return c


def campaigns():
    return [(k, campaign(k)) for k in KEYS]


def day_start(day=None):
    day = day or timezone.localdate()
    return timezone.make_aware(datetime.combine(day, time.min))


def marketing_users():
    return User.objects.filter(role__in=TEAM_ROLES)


def marketing_agents(active=True):
    qs = User.objects.filter(role=Role.MKT_AGENT)
    return qs.filter(is_active=True) if active else qs


# ------------------------------------------------------------------------------------------------ who works which campaign
def assigned_key(user):
    row = AgentCampaign.objects.filter(agent=user).first()
    return row.campaign if row else None


def assignments():
    return {a.agent_id: a.campaign for a in AgentCampaign.objects.all()}


# ------------------------------------------------------------------------------------------------ the pool
def order_by_journey(qs):
    """Furthest in the journey first; within a step the most recently active first."""
    rank = Case(*[When(reason=r, then=Value(i)) for r, i in ORDER.items()], default=Value(9), output_field=IntegerField())
    return qs.annotate(_rank=rank).order_by("_rank", "-last_activity", "id")


def callbacks_due(now):
    """lead id -> the time of the latest call-back the customer asked for today that has now come."""
    out = {}
    for c in MarketingCall.objects.filter(outcome="call_back", callback_at__gte=day_start(timezone.localtime(now).date()), callback_at__lte=now).order_by("callback_at"):
        out[c.lead_id] = c.callback_at
    return out


def pool(key, now=None):
    """Leads this campaign may ring right now: still in the pool, minus anybody already rung the most times a day allows, anybody spoken to or
    dealt with today, anybody who asked for a call-back later than now, and anybody who said no, was a wrong number or took a loan elsewhere
    within the recent window. Ordered furthest in the journey first."""
    now = now or timezone.now()
    start = day_start(timezone.localtime(now).date())
    today = LeadAttempt.objects.filter(attempt__started_at__gte=start)
    over_cap = today.values("lead_id").annotate(n=Count("id")).filter(n__gte=MAX_ATTEMPTS_PER_DAY).values("lead_id")
    talked = today.filter(attempt__connected_at__isnull=False).values("lead_id")
    done = MarketingCall.objects.filter(called_at__gte=start).exclude(outcome__in=["no_answer", "call_back"]).values("lead_id")
    closed = MarketingCall.objects.filter(outcome__in=CLOSED, called_at__gte=now - timedelta(days=settings.LOS_RECENT_DAYS)).values("lead_id")
    later = MarketingCall.objects.filter(outcome="call_back", callback_at__gt=now).values("lead_id")
    due = list(callbacks_due(now))        # a customer who asked to be rung later today and whose time has come is back in, however often they were rung
    qs = LosLead.objects.filter(campaign=key, in_pool=True).exclude(pk__in=done).exclude(pk__in=closed).exclude(pk__in=later)
    qs = qs.filter((~Q(pk__in=over_cap) & ~Q(pk__in=talked)) | Q(pk__in=due))
    return order_by_journey(qs)


def match_lead(number, key):
    """The lead a live call's number belongs to, in this campaign (the latest application if the customer has several)."""
    n = last10(number)
    if not n:
        return None
    return LosLead.objects.filter(campaign=key, mobile="91" + n).order_by("-in_pool", "-last_activity").first()


def lead_row(lead):
    return {"field_0": lead.mobile[2:] if lead.mobile.startswith("91") else lead.mobile, "field_1": (lead.name or "")[:60], "field_2": lead.application_id}


def push_pool(key, client, by=None, now=None):
    """Send the campaign's pool to its Smartflo list, furthest in the journey first, skipping leads already sent today (unless the customer's
    call-back time has come since). Returns (sent, total, error). Stops at the first Smartflo error; what was sent stays recorded."""
    now = now or timezone.now()
    camp = campaign(key)
    today = timezone.localtime(now).date()
    last = {}
    for lead_id, at in LeadPush.objects.filter(campaign=camp, pushed_on=today).values_list("lead_id", "pushed_at"):
        last[lead_id] = max(at, last.get(lead_id, at))
    due = callbacks_due(now)
    leads = [l for l in pool(key, now) if l.pk not in last or (l.pk in due and due[l.pk] > last[l.pk])]
    sent, error = 0, ""
    try:
        for i in range(0, len(leads), CHUNK):
            chunk = leads[i:i + CHUNK]
            client.bulk_add_leads(camp.smartflo_list_id, [lead_row(l) for l in chunk])
            LeadPush.objects.bulk_create([LeadPush(campaign=camp, lead=l, pushed_on=today, pushed_at=now) for l in chunk])
            sent += len(chunk)
    except SmartfloError as exc:
        error = str(exc)[:200]
    if leads:
        CampaignPush.objects.create(campaign=camp, by=by, leads=sent, ok=not error, error=error)
    if sent:
        camp.last_pushed_at, camp.last_pushed_count = timezone.now(), sent
        camp.save(update_fields=["last_pushed_at", "last_pushed_count"])
    return sent, len(leads), error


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
    nums = defaultdict(lambda: {"dials": 0, "connected": 0, "talk_seconds": 0, "spoken": 0, "will_complete": 0, "call_backs": 0, "needs_help": 0,
                                "not_interested": 0, "available_seconds": 0, "break_seconds": 0, "outcomes": 0})
    seen = set()
    for att in _marketing_attempts(start, end):
        seen.add(att.call_id)
        n = nums[att.session.user_id]
        n["dials"] += 1
        if att.connected_at:
            n["connected"] += 1
            n["talk_seconds"] += _seconds(att, now)
    for u in UnansweredCall.objects.filter(at__gte=start, at__lte=end).exclude(call_id__in=seen):
        nums[u.agent_id or 0]["dials"] += 1               # a call nobody answered: a dial, not a connection (key 0 when Smartflo names no agent)
    for c in MarketingCall.objects.filter(called_at__gte=start, called_at__lte=end):
        n = nums[c.agent_id]
        n["outcomes"] += 1
        if c.spoken:
            n["spoken"] += 1
        if c.outcome == "will_complete":
            n["will_complete"] += 1
        elif c.outcome == "call_back":
            n["call_backs"] += 1
        elif c.outcome == "needs_help":
            n["needs_help"] += 1
        elif c.outcome == "not_interested":
            n["not_interested"] += 1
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
    t["avg_talk"] = int(t["talk_seconds"] / t["connected"]) if t["connected"] else 0
    return dict(t)


def trend(days=14, now=None):
    """Per day for the last `days` days: dials, connected, spoken to, will complete."""
    now = now or timezone.now()
    today = timezone.localtime(now).date()
    first = today - timedelta(days=days - 1)
    start = day_start(first)
    rows = {first + timedelta(days=i): {"dials": 0, "connected": 0, "spoken": 0, "will_complete": 0} for i in range(days)}
    seen = set()
    for att in _marketing_attempts(start, now):
        seen.add(att.call_id)
        d = timezone.localtime(att.started_at).date()
        if d in rows:
            rows[d]["dials"] += 1
            rows[d]["connected"] += 1 if att.connected_at else 0
    for u in UnansweredCall.objects.filter(at__gte=start, at__lte=now).exclude(call_id__in=seen):
        d = timezone.localtime(u.at).date()
        if d in rows:
            rows[d]["dials"] += 1
    for c in MarketingCall.objects.filter(called_at__gte=start):
        d = timezone.localtime(c.called_at).date()
        if d in rows:
            rows[d]["spoken"] += 1 if c.spoken else 0
            rows[d]["will_complete"] += 1 if c.outcome == "will_complete" else 0
    return [{"date": d, **v} for d, v in sorted(rows.items())]


# ------------------------------------------------------------------------------------------------ live board
IDLE_SECONDS = 30


def current_lead(session):
    """The lead on this session's latest call that has not ended, else its latest call."""
    link = LeadAttempt.objects.filter(attempt__session=session).select_related("lead").order_by("-attempt__started_at", "-id").first()
    return link.lead if link else None


def ringing_now():
    """The Marketing customers Smartflo is ringing at this moment. Smartflo lists a dialler call as 'Waiting in Queue' with no agent until the
    customer answers, so these cannot be tied to an agent: each row is a customer, the campaign and how long it has been ringing.
    One Smartflo read is shared by everyone looking, for 4 seconds."""
    from django.core.cache import cache
    from dialer import views as dv

    cached = cache.get("mkt-ringing")
    if cached is not None:
        return cached
    rows = []
    # A call to one of our customers could also be another team's (Smartflo gives no campaign for a ringing call), so only campaigns that
    # are running and have an agent signed in can be ringing for Marketing.
    live_keys = [k for k, camp in campaigns() if camp.active and DialerSession.objects.filter(campaign=camp, ended_at__isnull=True, token_expires_at__gt=timezone.now()).exists()]
    if live_keys and dv.enabled():
        try:
            calls, _unparsed = parse_live_calls(dv.get_client().live_calls(settings.SMARTFLO_API_TOKEN, None))
        except SmartfloError:
            calls = []
        for c in calls:
            if call_phase(c["state"]) != "ringing":
                continue
            for key in live_keys:
                lead = match_lead(c["number"], key)
                if lead:
                    rows.append({"application_id": lead.application_id, "customer_name": lead.name, "campaign": key, "seconds": c["seconds"],
                                 "reason_label": REASONS.get(lead.reason, lead.reason)})
                    break
    cache.set("mkt-ringing", rows, 4)
    return rows


def live_board(now=None):
    """Every active Marketing agent: offline, on a break, on a call or free, with their campaign and the lead on the line. Built from what the
    CRM already holds (sessions and the agents' screens), so it makes no call to Smartflo."""
    now = now or timezone.now()
    sessions = {s.user_id: s for s in DialerSession.objects.filter(campaign__team="marketing", ended_at__isnull=True, token_expires_at__gt=now)}
    start = day_start()
    todays = {a: n for a, n in DialAttempt.objects.filter(session__campaign__team="marketing", started_at__gte=start)
              .values_list("session__user_id").annotate(n=Count("id"))}
    assign = assignments()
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
        lead = current_lead(s) if state == "on_call" else None
        waiting = None
        if state == "on_call":
            live = DialAttempt.objects.filter(session=s).exclude(state="ended").order_by("-id").first()
            if live is not None and live.state == "ringing":
                state = "ringing"              # Smartflo is ringing the customer, nobody has answered yet
        elif state == "available":
            last = DialAttempt.objects.filter(session=s).order_by("-id").first()
            since = (last.ended_at or last.started_at) if last else s.started_at
            waiting = max(0, int((now - since).total_seconds()))   # free, and Smartflo has not offered a customer for this long
        rows.append({"id": u.pk, "name": u.name, "state": state, "campaign": assign.get(u.pk, ""), "since": (s.paused_at or s.started_at) if s else None,
                     "application_id": lead.application_id if lead else "", "customer_name": lead.name if lead else "", "dials_today": todays.get(u.pk, 0),
                     "waiting_seconds": waiting})
    return rows
