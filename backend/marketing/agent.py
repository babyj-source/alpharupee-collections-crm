"""The Marketing agent's calling screen: sign in to the campaign the Marketing Head put the agent on (Smartflo shares that campaign's list among
its agents), take whichever customer comes next, save the outcome. Uses the same Smartflo plumbing as the Collections dialler, but nothing
here touches a loan or any Collections field."""
from datetime import timedelta

from django.core.cache import cache
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts.models import audit
from accounts.permissions import IsMarketing
from dialer import accounts, views as dv
from dialer.models import PAUSE_LABELS, PAUSE_REASONS, DialAttempt, DialerPause, DialerSession
from dialer.smartflo import SmartfloError, call_phase
from loans.workflow import CALL_END_HOUR, CALL_START_HOUR

from . import services
from .models import AgentStatus, LeadAttempt, LosLead, MarketingCall, Outcome, TargetSetting
from .serializers import OutcomeSerializer, call_row, lead_data, screen_pop

AUTO_NOANSWER_SECONDS = dv.AUTO_NOANSWER_SECONDS
# The Smartflo call outcome each Marketing outcome is reported as (the Collections outcome list is what Smartflo holds). The CRM keeps the real one.
SMARTFLO_CODE = {"will_complete": "will_pay_no_date", "call_back": "call_back_later", "needs_help": "call_back_later", "not_interested": "refuses",
                 "took_loan": "refuses", "wrong_number": "wrong_number", "no_answer": "no_answer"}
KEY_OF = {services.CAMPAIGNS[k][0]: k for k in services.CAMPAIGNS}       # dialler campaign key -> "approved" / "application"


class AgentView(APIView):
    permission_classes = [IsMarketing]
    allow_marketing = True
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "dial"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not request.user.is_mkt_agent:
            self.permission_denied(request, message="This screen is for Marketing agents.")


def _open_status(user, state, reason=""):
    now = timezone.now()
    AgentStatus.objects.filter(agent=user, ended_at__isnull=True).update(ended_at=now)
    if state:
        AgentStatus.objects.create(agent=user, state=state, reason=reason, started_at=now)


class StatusView(AgentView):
    """Before starting: is the dialler on, which campaign is this agent on and is it running, is this agent set up in Smartflo, is it calling hours."""

    def get(self, request):
        p = dv._profile(request.user)
        key = services.assigned_key(request.user)
        camp = services.campaign(key) if key else None
        return Response({"enabled": dv.enabled(), "in_window": dv.in_window(), "window": f"{CALL_START_HOUR:02d}:00-{CALL_END_HOUR:02d}:00",
                         "agent_ready": bool(p and p.smartflo_email),
                         "campaign": ({"key": key, "label": camp.label, "running": bool(camp.active and camp.configured)} if camp else None),
                         "break_reasons": [{"key": k, "label": v} for k, v in PAUSE_REASONS],
                         "outcomes": [{"key": k, "label": v} for k, v in Outcome.choices if k != "no_answer"]})


class StartSerializer(serializers.Serializer):
    smartflo_password = serializers.CharField(max_length=200, trim_whitespace=False)


class StartView(AgentView):
    throttle_scope = "dialer_login"

    def post(self, request):
        ser = StartSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        if not dv.enabled():
            return dv.bad("The dialler is switched off on this server.")
        if not dv.in_window():
            return dv.bad(f"Calling is only allowed between {CALL_START_HOUR:02d}:00 and {CALL_END_HOUR:02d}:00.")
        p = dv._profile(request.user)
        if not (p and p.smartflo_email):
            return dv.bad("Your Smartflo login id is not set up yet. Ask the Admin to add it.")
        key = services.assigned_key(request.user)
        if not key:
            return dv.bad("Your Marketing Head has not put you on a campaign yet. Ask them.")
        camp = services.campaign(key)
        if not (camp.active and camp.configured):
            return dv.bad("Your campaign is not running. Ask your Marketing Head.")
        client = dv.get_client()
        old, _expired = dv.current_session(request.user)
        if old:
            try:
                client.logout(dv.unseal(old.token_enc), old.campaign.smartflo_campaign_id)
            except SmartfloError:
                pass
            old.ended_at = timezone.now()
            old.save(update_fields=["ended_at"])
        try:
            token = client.agent_login(p.smartflo_email, request.data["smartflo_password"])
        except SmartfloError as exc:
            audit(request, "mkt_dialer_login_failed", user=request.user, detail=str(exc)[:200])
            if "too many login" in str(exc).lower():
                return dv.bad("Smartflo has paused sign-in for your login after several tries. Wait 5 minutes, then try again with the right password.", 429)
            if exc.status in (400, 401, 403, 422):
                return dv.bad("Smartflo did not accept that login id and password. " + str(exc).split(". ", 1)[-1][:120], 400)
            return dv.bad(str(exc), 502)
        left = []
        try:
            made = client.session_create(token, camp.smartflo_campaign_id, camp.label)
            left = (made.get("left") or []) if isinstance(made, dict) else []
            try:
                client.session_call(token, camp.smartflo_campaign_id, start=True)
            except SmartfloError as exc:
                if "on a call" not in str(exc).lower():
                    raise
                client.logout(token, camp.smartflo_campaign_id)
                client.session_create(token, camp.smartflo_campaign_id, camp.label)
                client.session_call(token, camp.smartflo_campaign_id, start=True)
        except SmartfloError as exc:
            return dv.bad(f"Signed in, but Smartflo would not start the session. {exc}", 502)
        s = DialerSession.objects.create(user=request.user, campaign=camp, token_enc=dv.seal(token),
                                         token_expires_at=timezone.now() + timedelta(minutes=dv.TOKEN_MINUTES))
        _open_status(request.user, "available")
        audit(request, "mkt_dialer_started", user=request.user, object_type="campaign", object_id=camp.pk)
        push = {"sent": 0, "total": 0, "error": ""}
        if not camp.pushes.filter(created_at__gte=services.day_start()).exists():     # the first agent in puts the day's list in
            sent, total, error = services.push_pool(key, client, by=request.user)
            push = {"sent": sent, "total": total, "error": error}
        return Response({"active": True, "expires_at": s.token_expires_at, "left": left, "push": push})


class StopView(AgentView):
    def post(self, request):
        s, _ = dv.current_session(request.user)
        if s:
            try:
                dv.get_client().logout(dv.unseal(s.token_enc), s.campaign.smartflo_campaign_id)
            except SmartfloError:
                pass
            now = timezone.now()
            DialerPause.objects.filter(session=s, ended_at__isnull=True).update(ended_at=now)
            s.ended_at, s.paused_at, s.pause_reason = now, None, ""
            s.save(update_fields=["ended_at", "paused_at", "pause_reason"])
            audit(request, "mkt_dialer_stopped", user=request.user, object_type="campaign", object_id=s.campaign_id)
        _open_status(request.user, None)
        return Response({"active": False})


class BreakSerializer(serializers.Serializer):
    reason = serializers.ChoiceField(choices=[k for k, _ in PAUSE_REASONS])


class BreakView(AgentView):
    """Take a break: Smartflo stops ringing new customers for this agent; the agent stays signed in. A call in progress finishes as usual."""

    def post(self, request):
        ser = BreakSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        reason = ser.validated_data["reason"]
        s, _ = dv.current_session(request.user)
        if not s:
            return dv.bad("Go available first.")
        if s.paused_at:
            return dv.bad("You are already on a break.")
        busy = bool(s.on_call or (s.last_unique_id and not s.released))
        try:
            dv.get_client().session_call(dv.unseal(s.token_enc), s.campaign.smartflo_campaign_id, start=False)
        except SmartfloError as exc:
            return dv.bad(f"Smartflo would not pause the campaign. {exc}", 502)
        s.paused_at, s.pause_reason = timezone.now(), reason
        s.save(update_fields=["paused_at", "pause_reason"])
        DialerPause.objects.create(session=s, user=request.user, reason=reason)
        _open_status(request.user, "break", reason)
        return Response({"paused": {"since": s.paused_at, "reason": reason, "label": PAUSE_LABELS[reason]}, "after_call": busy})


class BackView(AgentView):
    def post(self, request):
        s, expired = dv.current_session(request.user)
        if not s:
            return dv.bad("Your Smartflo session ran out. Go available again with your password." if expired else "Go available first.")
        if not s.paused_at:
            return Response({"paused": None})
        try:
            dv.get_client().session_call(dv.unseal(s.token_enc), s.campaign.smartflo_campaign_id, start=True)
        except SmartfloError as exc:
            if "on a call" not in str(exc).lower():
                return dv.bad(f"Smartflo would not resume the campaign. {exc}", 502)
        DialerPause.objects.filter(session=s, ended_at__isnull=True).update(ended_at=timezone.now())
        s.paused_at, s.pause_reason = None, ""
        s.save(update_fields=["paused_at", "pause_reason"])
        _open_status(request.user, "available")
        return Response({"paused": None})


# ------------------------------------------------------------------------------------------------ the live poll
def _track(s, calls, now, reliable):
    """Remember each call Smartflo makes for this session (and which lead it was to) and when it connected and ended. A call that ended
    unanswered, or that the customer cut within AUTO_NOANSWER_SECONDS of answering, is logged as 'No answer' by itself, and Smartflo is told,
    so the agent is not held up."""
    key = KEY_OF.get(s.campaign.key)
    live_ids = set()
    for c in calls:
        live_ids.add(c["id"])
        phase = call_phase(c["state"])
        att, created = DialAttempt.objects.get_or_create(session=s, call_id=c["id"], defaults={"started_at": now, "state": phase,
                                                                                         "caller_id": accounts.campaign_caller_id(s.campaign), "account": s.campaign.account})
        if created or not hasattr(att, "lead_link"):
            lead = services.match_lead(c["number"], key) if key else None
            if lead:
                LeadAttempt.objects.get_or_create(attempt=att, defaults={"lead": lead})
        if att.state == "ended":
            att.state, att.ended_at = phase, None
        if phase == "connected":
            att.state = "connected"
            att.connected_at = att.connected_at or now
        att.last_seen_at = now
        att.save()
    if not reliable:
        return
    for att in DialAttempt.objects.filter(session=s).exclude(state="ended").exclude(call_id__in=live_ids):
        att.state, att.ended_at = "ended", now
        att.save(update_fields=["state", "ended_at"])
        if att.connected_at is None:
            _auto_no_answer(s, att, "the customer did not answer")
            att.outcome_sent = True
            att.save(update_fields=["outcome_sent"])
            if s.last_unique_id == att.call_id and not s.released:
                s.released = True
                s.save(update_fields=["released"])
            continue
        talked = int(((att.last_seen_at or now) - att.connected_at).total_seconds())
        if AUTO_NOANSWER_SECONDS and talked < AUTO_NOANSWER_SECONDS and _auto_no_answer(
                s, att, f"the call lasted only {talked} seconds after it was answered, so the customer did not speak"):
            dv._release(s, SMARTFLO_CODE["no_answer"], att)


def _lead_of(att):
    link = LeadAttempt.objects.filter(attempt=att).select_related("lead").first()
    return link.lead if link else None


def _auto_no_answer(s, att, reason):
    """Log 'No answer' for a call nobody spoke on, once, unless the agent already saved an outcome for it."""
    lead = _lead_of(att)
    if lead is None or att.outcome_sent or MarketingCall.objects.filter(attempt=att).exists():
        return False
    MarketingCall.objects.create(agent=s.user, lead=lead, attempt=att, outcome="no_answer", note=f"Automatic: {reason}"[:300], called_at=att.started_at,
                                 talk_seconds=int(((att.last_seen_at or att.started_at) - att.connected_at).total_seconds()) if att.connected_at else 0)
    audit(None, "mkt_outcome_auto", user=s.user, object_type="los_lead", object_id=lead.pk, detail=f"no_answer: {reason}"[:200])
    return True


def _retry_release(s):
    """An outcome saved while the call was still on has not reached Smartflo: tell it once the call has ended. Never more often than every 8 s."""
    recent = timezone.now() - timedelta(minutes=30)
    for att in DialAttempt.objects.filter(session=s, state="ended", connected_at__isnull=False, outcome_sent=False, started_at__gte=recent).exclude(marketing_call=None):
        if cache.add(f"mkt-release-{s.pk}-{att.pk}", 1, 8):
            dv._release(s, SMARTFLO_CODE.get(att.marketing_call.outcome, "no_answer"), att)


def _history(lead, limit=8):
    return [call_row(c) for c in MarketingCall.objects.filter(lead=lead).select_related("agent", "lead")[:limit]]


class SessionView(AgentView):
    """Polled by the calling screen every few seconds."""

    def get(self, request):
        s, expired = dv.current_session(request.user)
        if not s:
            return Response({"active": False, "expired": expired})
        p = dv._profile(request.user)
        client = dv.get_client()
        if dv.enabled():
            dv.keep_fresh(s, client)
        now = timezone.now()
        out = {"active": True, "expires_at": s.token_expires_at, "paused": ({"since": s.paused_at, "reason": s.pause_reason, "label": PAUSE_LABELS.get(s.pause_reason, "")} if s.paused_at else None),
               "campaign": {"label": s.campaign.label, "running": bool(s.campaign.active)}, "call": None, "current": None, "history": [], "awaiting_outcome": False,
               "warning": "", "stats": {}}
        calls, _unparsed, via, warning = dv._live_for_agent(s, request.user, p, [])
        out["warning"] = warning
        s.last_seen_at, s.on_call = now, bool(calls)
        s.save(update_fields=["last_seen_at", "on_call"])
        if calls:
            call = calls[0]
            if call["id"] != s.last_unique_id:
                s.last_unique_id, s.released = call["id"], False
                s.save(update_fields=["last_unique_id", "released"])
            out["call"] = {"state": call["state"], "phase": call_phase(call["state"]), "seconds": call["seconds"]}
        _track(s, calls, now, reliable=not warning)
        _retry_release(s)
        s.refresh_from_db(fields=["released"])
        out["awaiting_outcome"] = bool(s.last_unique_id and not s.released)
        if out["call"] or out["awaiting_outcome"]:
            lead = _lead_of(DialAttempt.objects.filter(session=s, call_id=s.last_unique_id).first()) if s.last_unique_id else None
            if lead:
                out["current"] = {**lead_data(lead), **screen_pop(lead, request.user, p.agent_number if p else ""), "history": _history(lead)}
        out["stats"] = my_numbers(request.user, now)
        out["calls"] = [call_row(c) for c in MarketingCall.objects.filter(agent=request.user, called_at__gte=services.day_start()).select_related("agent", "lead")[:15]]
        return Response(out)


def my_numbers(user, now=None):
    now = now or timezone.now()
    n = services.agent_numbers(services.day_start(), now, now).get(user.pk, {})
    t = TargetSetting.objects.filter(agent=user).first()
    return {"dials": n.get("dials", 0), "connected": n.get("connected", 0), "spoken": n.get("spoken", 0), "will_complete": n.get("will_complete", 0),
            "call_backs": n.get("call_backs", 0), "talk_seconds": n.get("talk_seconds", 0),
            "target_dials": t.dials if t else 40, "target_talks": t.talks if t else 15}


class OutcomeView(AgentView):
    """Save what happened on the call. Writes only Marketing's own records, then tells Smartflo so the next customer is dialled."""

    def post(self, request):
        ser = OutcomeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        lead = LosLead.objects.filter(pk=d["lead"]).first()
        s, _ = dv.current_session(request.user)
        mine = LeadAttempt.objects.filter(lead=lead, attempt__session__user=request.user, attempt__started_at__gte=services.day_start()) if lead else None
        if lead is None or not mine.exists():
            return dv.bad("That customer is not on your line.", 404)
        att = (DialAttempt.objects.filter(session=s, lead_link__lead=lead, connected_at__isnull=False, outcome_sent=False).order_by("-started_at", "-id").first()
               if s else None)
        if att is None and s:
            att = DialAttempt.objects.filter(session=s, lead_link__lead=lead, connected_at__isnull=False).order_by("-started_at", "-id").first()
        now = timezone.now()
        talk = int(((att.ended_at or att.last_seen_at or now) - att.connected_at).total_seconds()) if att and att.connected_at else 0
        fields = {"agent": request.user, "lead": lead, "outcome": d["outcome"], "note": d["note"].strip(),
                  "callback_at": d.get("callback_at") if d["outcome"] == "call_back" else None}
        if att is not None and MarketingCall.objects.filter(attempt=att).exists():
            MarketingCall.objects.filter(attempt=att).update(**fields)
            call = MarketingCall.objects.get(attempt=att)
        else:
            call = MarketingCall.objects.create(attempt=att, called_at=att.started_at if att else now, talk_seconds=talk, **fields)
        audit(request, "mkt_outcome_saved", user=request.user, object_type="los_lead", object_id=lead.pk, detail=d["outcome"])
        released, warning = True, ""
        if s:
            code = SMARTFLO_CODE[d["outcome"]]
            if att and att.state != "ended" and dv._status_id(code):
                released, warning = False, "Outcome saved. Smartflo will be told as soon as the call ends."
            elif att:
                released, warning = dv._release(s, code, att)
            elif s.last_unique_id and not s.released:
                released, warning = dv._release(s, code)
        return Response({"call": call_row(call), "released": released, "warning": warning})
