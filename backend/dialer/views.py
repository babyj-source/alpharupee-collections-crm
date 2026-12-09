import base64
import hashlib
import re
from collections import defaultdict
from datetime import datetime, time, timedelta
from types import SimpleNamespace
from time import sleep

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, ProtectedError, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.text import slugify
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts.models import Role, User, audit
from accounts.permissions import IsAdmin, IsHead
from loans.models import ACTIVE_Q, Activity, CallAccess, Loan
from loans.phones import normalise_mobile
from loans.serializers import LoanSerializer
from loans.views import DispositionView, scoped
from loans.workflow import CALL_END_HOUR, CALL_START_HOUR, CONNECTED, DISPOSITION_LABELS, DISPOSITIONS

from . import accounts
from .models import PAUSE_LABELS, PAUSE_REASONS, AccountLogin, AgentRoute, Campaign, CampaignSlot, CampaignPush, DialAttempt, DialerPause, DialerProfile, DialerSession, DispositionMap, PushedLead
from .lists import purge_stale
from .pools import RULE_DEFAULTS, campaign_loans, clean_rules, lead_pairs, lead_rows, rules_summary
from . import setup as smartflo_setup
from .smartflo import SmartfloClient, SmartfloDisabled, SmartfloError, call_phase, last10, parse_live_calls, walk_dicts

TOKEN_MINUTES = 55  # Smartflo agent tokens last one hour
ACCESS_HOURS = 3
CHUNK = 500


def get_client(account="main"):  # a function so tests can swap it
    return SmartfloClient(account=account)


def enabled(account="main"):
    return bool(settings.SMARTFLO_ENABLED and accounts.token(account))


def in_window(now=None):
    h = timezone.localtime(now or timezone.now()).hour
    return CALL_START_HOUR <= h < CALL_END_HOUR


def _fernet():
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(settings.SECRET_KEY.encode()).digest()))


def seal(token):
    return _fernet().encrypt(token.encode()).decode()


def unseal(blob):
    try:
        return _fernet().decrypt(blob.encode()).decode()
    except InvalidToken:
        return ""


def bad(msg, code=status.HTTP_400_BAD_REQUEST):
    return Response({"detail": msg}, status=code)


def _digits_field(max_len=12):
    return serializers.RegexField(r"^\d*$", max_length=max_len, allow_blank=True, required=False,
                                  error_messages={"invalid": "Digits only."})


# ------------------------------------------------------------------ campaigns
def _campaign_row(c, user):
    row = {"key": c.key, "label": c.label, "custom": c.custom, "eligible": len(lead_rows(campaign_loans(c))), "configured": c.configured or c.per_agent,
           "per_agent": c.per_agent, "agent_campaigns": c.routes.filter(account=c.account).count() if c.per_agent else 0,
           "account": c.account, "account_label": accounts.label(c.account), "caller_id": c.caller_id or accounts.caller_id(c.account),
           "caller_id_own": c.caller_id, "active": c.active, "last_pushed_at": c.last_pushed_at, "last_pushed_count": c.last_pushed_count}
    if user.is_head:
        row.update({"smartflo_campaign_id": c.smartflo_campaign_id, "smartflo_list_id": c.smartflo_list_id,
                    "rules": {**RULE_DEFAULTS, **(c.rules or {})} if c.custom else None, "summary": rules_summary(c)})
    else:
        row["mine"] = len(lead_rows(campaign_loans(c).filter(assigned_agent=user)))
    return row


class PoolListView(APIView):
    """Every campaign with how many customers are in it. Customers are not listed here, only how many.
    Agents also get how many of those are allocated to them (that is what gets pushed when they start)."""

    def get(self, request):
        return Response({"enabled": enabled(), "in_window": in_window(), "accounts": accounts.describe(),
                         "pools": [_campaign_row(c, request.user) for c in Campaign.objects.filter(team="collections")]})


def route_ids(camp, user):
    """(Smartflo campaign id, lead-list id) this agent works in. A per-agent campaign has one of each for every agent (made at their first
    start); any other campaign has one shared by everybody."""
    if camp.per_agent:
        r = AgentRoute.objects.filter(campaign=camp, user=user, account=camp.account).first()
        if r:
            return r.smartflo_campaign_id, r.smartflo_list_id
        # No campaign of their own yet: a session opened before the switch was ticked is still in the shared one, so stop, pause and the rest
        # must keep addressing that one.
    return camp.smartflo_campaign_id, camp.smartflo_list_id


def push_for_agent(camp, user, client):
    """Send this agent's own customers in the campaign to its Smartflo lead list, skipping anyone already sent today.
    Returns (sent, total, error). Stops at the first Smartflo error; what was sent stays recorded."""
    today = timezone.localdate()
    done = PushedLead.objects.filter(campaign=camp, pushed_on=today).values("loan_id")
    pairs = lead_pairs(campaign_loans(camp).filter(assigned_agent=user).exclude(pk__in=done))
    sent, error = 0, ""
    try:
        for i in range(0, len(pairs), CHUNK):
            chunk = pairs[i:i + CHUNK]
            client.bulk_add_leads(route_ids(camp, user)[1], [row for _pk, row in chunk])
            PushedLead.objects.bulk_create([PushedLead(campaign=camp, loan_id=pk, pushed_on=today, user=user) for pk, _row in chunk],
                                           ignore_conflicts=True)
            sent += len(chunk)
    except SmartfloError as exc:
        error = str(exc)[:200]
    if pairs:
        CampaignPush.objects.create(campaign=camp, by=user, leads=sent, ok=not error, error=error)
    if sent:
        camp.last_pushed_at, camp.last_pushed_count = timezone.now(), sent
        camp.save(update_fields=["last_pushed_at", "last_pushed_count"])
    return sent, len(pairs), error


# Outcomes after which a customer must NOT be rung again today: spoken to, a wrong number, or asked to be called back later.
LEAVE_ALONE = set(CONNECTED) | {"wrong_number", "call_back_later"}


def unreached_today(camp, user):
    """The sent-today rows (PushedLead) of this agent's customers in this campaign who have not been reached: Smartflo never connected a call
    to them today and no outcome that closes them (spoken to, wrong number, call back later) is logged. 'No answer' and 'not reachable' count
    as not reached, so they are the ones rung again."""
    today = timezone.localdate()
    start = timezone.make_aware(datetime.combine(today, time.min))
    mine = PushedLead.objects.filter(campaign=camp, pushed_on=today, user=user)
    loans = mine.values("loan_id")
    talked = DialAttempt.objects.filter(loan_id__in=loans, connected_at__gte=start).values("loan_id")
    closed = Activity.objects.filter(kind=Activity.Kind.DISPOSITION, loan_id__in=loans, created_at__gte=start,
                                     disposition__in=LEAVE_ALONE).values("loan_id")
    return mine.exclude(loan_id__in=talked).exclude(loan_id__in=closed)


REDIAL_BATCH = 30   # customers put back per go: Smartflo's request limit is shared by every agent, so a big list is done a batch at a time


class ClearWarning(str):
    """The warning from _clear_leads; `partial` is True when some leads were already deleted one by one before Smartflo stopped."""
    partial = False


def redial_unreached(camp, user, client):
    """Clear a batch of this agent's not-yet-reached customers from the Smartflo list and send them as new, so Smartflo rings them again now
    instead of waiting out its retry time. Customers already spoken to are left alone. If Smartflo will not clear them, nothing is sent (sending
    on top would only duplicate them) and the agent is asked to try again. Returns (resent, sent, total, error, warning, left): `resent` is how
    many earlier customers were put back, `left` how many still wait for another go."""
    unreached = list(unreached_today(camp, user).values_list("pk", "loan_id", "withdrawn"))
    batch, left = unreached[:REDIAL_BATCH], max(len(unreached) - REDIAL_BATCH, 0)
    ids = [loan_id for _pk, loan_id, _w in batch]
    # customers taken out of the list earlier (the agent had left) are not in Smartflo any more: nothing to clear, just send them again
    in_list = [loan_id for _pk, loan_id, w in batch if not w]
    rows = [row for _pk, row in lead_pairs(Loan.objects.filter(pk__in=in_list))] if in_list else []
    warning = _clear_leads(client, route_ids(camp, user)[1], rows) if rows else ""
    if warning and not getattr(warning, "partial", False):
        return 0, 0, len(ids), "Smartflo is busy or would not clear the old entries, so nothing was changed. Wait a minute and try again.", str(warning), len(unreached)
    PushedLead.objects.filter(pk__in=[pk for pk, _l, _w in batch]).delete()
    sent, total, error = push_for_agent(camp, user, client)
    return len(ids), sent, total, error, str(warning), left


WITHDRAW_BATCH = REDIAL_BATCH


def withdraw_leads(camp, user, client):
    """Take this agent's not-yet-reached customers out of the campaign's shared Smartflo list. All agents of a campaign share one list and
    Smartflo hands the next customer to whichever agent is free, so customers of an agent who is not signed in to the campaign would
    be rung by a colleague. The rows stay recorded (withdrawn) so the agent's next start puts them back. Never raises: Smartflo being busy
    only means they stay in the list until the next try. Returns how many were taken out."""
    if camp.per_agent:               # the agent's list is their own: nobody else rings from it
        return 0
    rows_qs = unreached_today(camp, user).filter(withdrawn=False)
    batch = list(rows_qs.values_list("pk", "loan_id")[:WITHDRAW_BATCH])
    if not batch:
        return 0
    rows = [row for _pk, row in lead_pairs(Loan.objects.filter(pk__in=[l for _p, l in batch]))]
    if not rows:
        return 0
    try:
        warning = _clear_leads(client, route_ids(camp, user)[1], rows)
    except SmartfloError:
        return 0
    if warning:                      # busy, refused or only some cleared: leave them as they are and try again at the next start or stop
        return 0
    PushedLead.objects.filter(pk__in=[p for p, _l in batch]).update(withdrawn=True)
    return len(batch)


def withdraw_absent_agents(camp, client, keep_user=None):
    """Before a campaign is rung, take out of its shared list the customers of agents who are not signed in to it any more (they stopped,
    switched campaign, or their session lapsed), so the agents who are signed in only ring their own customers."""
    if camp.per_agent:
        return 0
    now = timezone.now()
    active = set(DialerSession.objects.filter(campaign=camp, ended_at__isnull=True, token_expires_at__gt=now).values_list("user_id", flat=True))
    owners = set(PushedLead.objects.filter(campaign=camp, pushed_on=timezone.localdate(), withdrawn=False).values_list("user_id", flat=True))
    taken = 0
    for uid in owners - active - {None, getattr(keep_user, "pk", None)}:
        user = User.objects.filter(pk=uid).first()
        if user:
            taken += withdraw_leads(camp, user, client)
    return taken


class CampaignWriteSerializer(serializers.Serializer):
    label = serializers.CharField(max_length=60, required=False)
    rules = serializers.DictField(required=False)
    smartflo_campaign_id = _digits_field()
    smartflo_list_id = _digits_field()
    per_agent = serializers.BooleanField(required=False)
    active = serializers.BooleanField(required=False)


def _unique_key(label):
    base = "c_" + (slugify(label).replace("-", "_")[:24] or "campaign")
    key, n = base, 2
    while Campaign.objects.filter(key=key).exists():
        key, n = f"{base}_{n}", n + 1
    return key


class CampaignCreateView(APIView):
    """Head or Admin: add a campaign that picks its customers by rules (days past due, overdue amount, product)."""

    permission_classes = [IsHead]

    def post(self, request):
        ser = CampaignWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        label = (d.get("label") or "").strip()
        if not label:
            return bad("Give the campaign a name.")
        if Campaign.objects.filter(label__iexact=label).exists():
            return bad("A campaign with that name already exists.")
        rules, err = clean_rules(d.get("rules"))
        if err:
            return bad(err)
        camp = Campaign(key=_unique_key(label), label=label, custom=True, rules=rules, sort=100 + Campaign.objects.count(),
                        smartflo_campaign_id=d.get("smartflo_campaign_id", ""), smartflo_list_id=d.get("smartflo_list_id", ""),
                        updated_by=request.user)
        camp.per_agent = bool(d.get("per_agent"))
        if d.get("active") and not (camp.configured or camp.per_agent):
            return bad("Enter both the Smartflo campaign id and the lead-list id before switching a campaign on.")
        camp.active = bool(d.get("active"))
        camp.save()
        audit(request, "campaign_created", user=request.user, object_type="campaign", object_id=camp.pk, detail=camp.key)
        return Response(_campaign_row(camp, request.user), status=201)


# ------------------------------------------------------------------ admin setup
class SetupView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        acct = accounts.clean(request.query_params.get("account"))
        if acct == accounts.MAIN:
            profiles = {p.user_id: SimpleNamespace(smartflo_email=p.smartflo_email, agent_number=p.agent_number) for p in DialerProfile.objects.all()}
        else:
            profiles = {p.user_id: SimpleNamespace(smartflo_email=p.login_id, agent_number=p.agent_number) for p in AccountLogin.objects.filter(account=acct)}
        rows = DispositionMap.objects.filter(account=acct)
        maps = {m.crm_code: m.smartflo_status_id for m in rows}
        codes = {m.crm_code: m.smartflo_code for m in rows}
        agents = User.objects.filter(role__in=[Role.AGENT, Role.MKT_AGENT], is_active=True).order_by("name")
        return Response({
            "accounts": accounts.describe(), "account": acct,
            "status": {"enabled": bool(settings.SMARTFLO_ENABLED), "token_set": accounts.configured(acct),
                       "caller_id_set": bool(accounts.caller_id(acct)), "outcome_list_id": smartflo_setup.outcome_list_id(acct)},
            "dispositions": [{"code": k, "label": v[0], "smartflo_status_id": maps.get(k, ""), "smartflo_code": codes.get(k, "")} for k, v in DISPOSITIONS.items()],
            "agents": [{"id": a.pk, "name": a.name, "email": a.email,
                        "smartflo_email": profiles[a.pk].smartflo_email if a.pk in profiles else "",
                        "agent_number": profiles[a.pk].agent_number if a.pk in profiles else ""} for a in agents],
        })


class SmartfloUsersView(APIView):
    """Admin: the users in the Smartflo account (name, login id, agent number) so CRM agents can be matched to them."""

    permission_classes = [IsAdmin]

    def get(self, request):
        acct = accounts.clean(request.query_params.get("account"))
        if not enabled(acct):
            return bad("Smartflo is switched off on this server, or no token is set for that account.")
        try:
            return Response({"users": smartflo_setup.users_for_screen(get_client(acct))})
        except SmartfloError as exc:
            return bad(str(exc), 502)


class SmartfloOutcomesView(APIView):
    """Admin: create the call-outcome list in Smartflo and save each outcome's Smartflo id."""

    permission_classes = [IsAdmin]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "admin"

    def post(self, request):
        acct = accounts.clean(request.data.get("account"))
        if not enabled(acct):
            return bad("Smartflo is switched off on this server, or no token is set for that account.")
        try:
            res = smartflo_setup.provision_outcomes(get_client(acct), acct)
        except smartflo_setup.SetupError as exc:
            return bad(str(exc))
        except SmartfloError as exc:
            return bad(f"Smartflo refused the request. {exc}", 502)
        audit(request, "smartflo_outcomes_created", user=request.user, detail=f"{acct}: list {res['list_id']}, {res['mapped']} mapped")
        return Response(res)


class SmartfloRulesView(APIView):
    """Admin: send the CRM's retry rules (dial_status etc.) to a campaign that already exists in Smartflo. key "all" does every connected campaign."""

    permission_classes = [IsAdmin]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "admin"

    def post(self, request, key):
        if not enabled() and not any(enabled(a) for a in accounts.available()):
            return bad("Smartflo is switched off on this server, or no token is set.")
        camps = (Campaign.objects.filter(team="collections").filter(Q(routes__isnull=False) | ~Q(smartflo_campaign_id="")).distinct() if key == "all"
                 else [get_object_or_404(Campaign, key=key)])
        done, failed = [], []
        for camp in camps:
            try:
                smartflo_setup.apply_dial_rules_everywhere(camp, get_client(camp.account))
                done.append(camp.label)
            except smartflo_setup.SetupError as exc:
                failed.append(f"{camp.label}: {exc}")
            except SmartfloError as exc:
                failed.append(f"{camp.label}: {str(exc)[:200]}")
        audit(request, "smartflo_rules_updated", user=request.user, detail=f"{len(done)} updated, {len(failed)} failed")
        return Response({"updated": done, "failed": failed})


class SmartfloCampaignView(APIView):
    """Admin: create the lead list and the dialler campaign in Smartflo for one CRM campaign and save their ids on it."""

    permission_classes = [IsAdmin]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "admin"

    def post(self, request, key):
        camp = get_object_or_404(Campaign, key=key)
        if not enabled(camp.account):
            return bad("Smartflo is switched off on this server, or no token is set for this campaign's account.")
        try:
            res = smartflo_setup.provision_campaign(camp, get_client(camp.account))
        except smartflo_setup.SetupError as exc:
            return bad(str(exc))
        except SmartfloError as exc:
            return bad(f"Smartflo refused the request. {exc}", 502)
        audit(request, "smartflo_campaign_created", user=request.user, object_type="campaign", object_id=camp.pk,
              detail=f"{camp.key}: campaign {res['campaign_id']}, list {res['list_id']}")
        return Response({**res, "campaign": _campaign_row(camp, request.user)})


class CampaignUpdateView(APIView):
    """Head or Admin: edit a campaign's Smartflo ids, switch it on or off, and (custom campaigns only) rename it or change its rules."""

    permission_classes = [IsHead]

    def put(self, request, key):
        camp = get_object_or_404(Campaign, key=key, team="collections")
        ser = CampaignWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        if camp.custom:
            if "label" in d:
                label = d["label"].strip()
                if not label or Campaign.objects.filter(label__iexact=label).exclude(pk=camp.pk).exists():
                    return bad("Give the campaign a name that is not already used.")
                camp.label = label
            if "rules" in d:
                rules, err = clean_rules(d["rules"])
                if err:
                    return bad(err)
                camp.rules = rules
        for k in ("smartflo_campaign_id", "smartflo_list_id", "active", "per_agent"):
            if k in d:
                setattr(camp, k, d[k])
        if camp.active and not camp.startable:
            return bad("Enter both the Smartflo campaign id and the lead-list id before switching a campaign on.")
        camp.updated_by = request.user
        camp.save()
        audit(request, "campaign_updated", user=request.user, object_type="campaign", object_id=camp.pk, detail=f"{key} active={camp.active}")
        return Response(_campaign_row(camp, request.user))

    def delete(self, request, key):
        camp = get_object_or_404(Campaign, key=key, team="collections")
        if not camp.custom:
            return bad("The built-in campaigns cannot be deleted. Switch them off instead.")
        try:
            camp.delete()
        except ProtectedError:
            return bad("Agents have already dialled in this campaign, so it cannot be deleted. Switch it off instead.")
        audit(request, "campaign_deleted", user=request.user, object_type="campaign", detail=key)
        return Response(status=204)


class NumbersView(APIView):
    """Head: the outgoing numbers on one Smartflo account (the 1600 account or the second one), for the number picker."""

    permission_classes = [IsHead]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "admin"

    def get(self, request):
        acct = accounts.clean(request.query_params.get("account"))
        if not enabled(acct):
            return bad("Smartflo is switched off on this server, or no token is set for that account.")
        try:
            numbers = smartflo_setup.numbers_for_screen(get_client(acct))
        except SmartfloError as exc:
            return bad(f"Smartflo would not show its numbers. {exc}", 502)
        return Response({"account": acct, "default": accounts.caller_id(acct), "numbers": numbers})


class DiallingSerializer(serializers.Serializer):
    account = serializers.ChoiceField(choices=list(accounts.KEYS), required=False)
    caller_id = serializers.RegexField(r"^\d{0,20}$", required=False, allow_blank=True, error_messages={"invalid": "Digits only."})


class CampaignDiallingView(APIView):
    """Head: which Smartflo account (and which outgoing number on it) a Collections campaign dials from. Switching the account moves the
    campaign to that account's own Smartflo campaign and lead list, so nobody can be signed in to it while it moves."""

    permission_classes = [IsHead]

    def put(self, request, key):
        camp = get_object_or_404(Campaign, key=key, team="collections")
        ser = DiallingSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        new_acct = d.get("account", camp.account)
        if new_acct != camp.account and not accounts.configured(new_acct):
            return bad("That Smartflo account is not set up on the server yet (its token is missing).")
        note = ""
        if new_acct != camp.account:
            busy = DialerSession.objects.filter(campaign=camp, ended_at__isnull=True, token_expires_at__gt=timezone.now()).select_related("user")
            if busy.exists():
                who = ", ".join(sorted({x.user.name or x.user.email for x in busy})[:5])
                return bad(f"{busy.count()} agent(s) are signed in to this campaign ({who}). Ask them to press Stop first, then switch the account.")
        number = d.get("caller_id", None)
        if new_acct != camp.account and number is None:
            number = ""      # the old account's number does not exist on the new one: use the new account's default
        if number:
            if not enabled(new_acct):
                return bad("Smartflo is switched off on this server, so the number cannot be checked.")
            try:
                smartflo_setup.caller_did_id(get_client(new_acct), number, new_acct)
            except smartflo_setup.SetupError as exc:
                return bad(str(exc))
            except SmartfloError as exc:
                return bad(f"Smartflo would not show its numbers. {exc}", 502)
        old_acct, old_number = camp.account, camp.caller_id
        with transaction.atomic():
            if new_acct != old_acct:
                CampaignSlot.objects.update_or_create(campaign=camp, account=old_acct, defaults={
                    "smartflo_campaign_id": camp.smartflo_campaign_id, "smartflo_list_id": camp.smartflo_list_id})
                slot = CampaignSlot.objects.filter(campaign=camp, account=new_acct).first()
                camp.smartflo_campaign_id = slot.smartflo_campaign_id if slot else ""
                camp.smartflo_list_id = slot.smartflo_list_id if slot else ""
                camp.account = new_acct
                # Today's customers went to the other account's list: send them again to this one.
                PushedLead.objects.filter(campaign=camp, pushed_on=timezone.localdate()).delete()
                if camp.active and not camp.startable:
                    camp.active = False
                    note = ("The campaign is switched off because it has no campaign in this Smartflo account yet. Press “Create it in Smartflo” "
                            "(or enter its ids), then switch it on.")
            if number is not None:
                camp.caller_id = number
            camp.updated_by = request.user
            camp.save()
        # Tell Smartflo the number, when this account already has a campaign for it.
        if (number is not None or new_acct != old_acct) and enabled(camp.account) and (camp.smartflo_campaign_id or camp.routes.filter(account=camp.account).exists()):
            try:
                smartflo_setup.apply_caller_id(camp, get_client(camp.account))
            except (smartflo_setup.SetupError, SmartfloError) as exc:
                note = (note + " " if note else "") + f"The CRM saved the choice, but Smartflo did not take the number: {str(exc)[:200]}"
        audit(request, "campaign_dialling_changed", user=request.user, object_type="campaign", object_id=camp.pk,
              detail=f"{key}: account {old_acct}->{camp.account}, number {old_number or 'default'}->{camp.caller_id or 'default'}")
        return Response({**_campaign_row(camp, request.user), "note": note})


class DispositionMapView(APIView):
    permission_classes = [IsAdmin]

    def put(self, request):
        acct = accounts.clean(request.data.get("account"))
        data = request.data.get("map")
        if not isinstance(data, dict):
            return bad("Send the outcome-to-Smartflo map.")
        for code, sid in data.items():
            if code not in DISPOSITIONS or not str(sid or "").isdigit() and str(sid or "") != "":
                return bad(f"Check the entry for “{DISPOSITION_LABELS.get(code, code)}”: Smartflo ids are numbers.")
        codes = request.data.get("codes") or {}
        if not isinstance(codes, dict) or any(c not in DISPOSITIONS or not re.fullmatch(r"[A-Za-z0-9]{0,5}", str(v or "")) for c, v in codes.items()):
            return bad("Smartflo codes are letters and digits only, 5 characters at most.")
        for code, sid in data.items():
            defaults = {"smartflo_status_id": str(sid or "")}
            if code in codes:
                defaults["smartflo_code"] = str(codes[code] or "")
            DispositionMap.objects.update_or_create(crm_code=code, account=acct, defaults=defaults)
        audit(request, "dialer_setup_changed", user=request.user, detail=f"disposition map ({acct})")
        return Response({"ok": True})


class ProfileSerializer(serializers.Serializer):
    # Despite the name (kept so no migration is needed) this is the agent's Smartflo LOGIN ID: the vendor's own sample signs in with a
    # plain id, not an e-mail address.
    smartflo_email = serializers.RegexField(r"^\S*$", max_length=120, allow_blank=True, required=False,
                                            error_messages={"invalid": "The login id cannot contain spaces."})
    agent_number = _digits_field(20)


class AgentProfileView(APIView):
    permission_classes = [IsAdmin]

    def put(self, request, user_id):
        user = get_object_or_404(User, pk=user_id, is_active=True)
        ser = ProfileSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        acct = accounts.clean(request.data.get("account"))
        if acct == accounts.MAIN:
            DialerProfile.objects.update_or_create(user=user, defaults=ser.validated_data)
        else:
            d = ser.validated_data
            fields = {k: v for k, v in (("login_id", d.get("smartflo_email")), ("agent_number", d.get("agent_number"))) if v is not None}
            AccountLogin.objects.update_or_create(user=user, account=acct, defaults=fields)
        audit(request, "dialer_setup_changed", user=request.user, object_type="user", object_id=user.pk, detail=f"agent mapping ({acct})")
        return Response({"ok": True})


class CheckView(APIView):
    """Admin: can this server reach Smartflo with the stored token? Returns field names only, never values."""

    permission_classes = [IsAdmin]

    def post(self, request):
        acct = accounts.clean(request.data.get("account"))
        if not enabled(acct):
            return Response({"ok": False, "detail": "Switched off, or no token is set on the server for that account."})
        try:
            data = get_client(acct).probe()
        except SmartfloError as exc:
            return Response({"ok": False, "detail": str(exc)})
        return Response({"ok": True, "fields": sorted(str(k) for k in data.keys())[:20] if isinstance(data, dict) else []})


# ------------------------------------------------------------------ the agent's dialler session
def _profile(user, account="main"):
    return accounts.profile_for(user, account)


def current_session(user):
    s = DialerSession.objects.filter(user=user, ended_at__isnull=True).select_related("campaign").order_by("-id").first()
    if s and s.token_expires_at <= timezone.now():
        s.ended_at = timezone.now()
        s.save(update_fields=["ended_at"])
        return None, True
    return s, False


REFRESH_WITHIN = timedelta(minutes=12)   # renew the agent's token when this little is left (it lasts an hour)


def keep_fresh(s, client):
    """Swap the agent's token for a new one shortly before it lapses, so a shift does not end (and the session call stay running)
    after an hour. If Smartflo will not renew it, nothing changes and the session ends at the old expiry as before."""
    if s.token_expires_at - timezone.now() > REFRESH_WITHIN:
        return
    try:
        new = client.refresh(unseal(s.token_enc))
    except SmartfloError:
        return
    s.token_enc, s.token_expires_at = seal(new), timezone.now() + timedelta(minutes=TOKEN_MINUTES)
    s.save(update_fields=["token_enc", "token_expires_at"])


class StatusView(APIView):
    """What the agent screen needs before starting: is the dialler on, is this agent mapped, is it calling hours."""

    def get(self, request):
        p = _profile(request.user)
        ready = {a: bool((q := _profile(request.user, a)) and q.smartflo_email) for a in accounts.available()}
        return Response({"enabled": enabled(), "in_window": in_window(), "window": f"{CALL_START_HOUR:02d}:00-{CALL_END_HOUR:02d}:00",
                         "agent_ready": bool(p and p.smartflo_email), "agent_ready_by_account": ready, "can_click_to_call": bool(p and p.agent_number),
                         "pause_reasons": [{"key": k, "label": v} for k, v in PAUSE_REASONS]})


class StartSerializer(serializers.Serializer):
    campaign = serializers.CharField(max_length=40)
    smartflo_password = serializers.CharField(max_length=200, trim_whitespace=False)


class SessionStartView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "dialer_login"

    def post(self, request):
        ser = StartSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        if not in_window():
            return bad(f"Calling is only allowed between {CALL_START_HOUR:02d}:00 and {CALL_END_HOUR:02d}:00.")
        camp = Campaign.objects.filter(key=d["campaign"], team="collections").first()
        if camp is None:
            return bad("Unknown campaign.")
        acct = camp.account      # the Smartflo account this campaign dials from: its own token, the agent's login id there, its own lists
        if not enabled(acct):
            return bad("The dialler is switched off on this server.")
        p = _profile(request.user, acct)
        if not (p and p.smartflo_email):
            return bad(accounts.not_ready_text(acct))
        if not camp.startable:
            return bad("This campaign is not switched on yet.")
        client = get_client(acct)
        old, _expired = current_session(request.user)
        if old:
            old_client = get_client(old.campaign.account)      # the old session may be in the other Smartflo account
            try:
                old_client.logout(unseal(old.token_enc), route_ids(old.campaign, request.user)[0])
            except SmartfloError:
                pass
            old.ended_at = timezone.now()
            old.save(update_fields=["ended_at"])
            if old.campaign_id != camp.pk:
                withdraw_leads(old.campaign, request.user, old_client)   # the agent leaves that campaign: its shared list must not hold their customers
        try:
            token = client.agent_login(p.smartflo_email, d["smartflo_password"])
        except SmartfloError as exc:
            audit(request, "dialer_login_failed", user=request.user, detail=str(exc)[:200])
            if "too many login" in str(exc).lower():
                return bad("Smartflo has paused sign-in for your login after several tries. Wait 5 minutes, then try again with the right password.", 429)
            if exc.status in (400, 401, 403, 422):
                return bad("Smartflo did not accept that login id and password. " + str(exc).split(". ", 1)[-1][:120], 400)
            return bad(str(exc), 502)
        left = []
        cid, sname = camp.smartflo_campaign_id, camp.label
        if camp.per_agent:
            # The agent's own Smartflo campaign and lead list, made the first time they start this campaign and used from then on.
            try:
                route = smartflo_setup.provision_agent_route(camp, request.user, client)
            except smartflo_setup.SetupError as exc:
                return bad(str(exc))
            except SmartfloError as exc:
                return bad(f"Signed in, but Smartflo would not make your campaign. {exc}", 502)
            cid, sname = route.smartflo_campaign_id, route.smartflo_name
        try:
            made = client.session_create(token, cid, sname)
            left = (made.get("left") or []) if isinstance(made, dict) else []
            try:
                client.session_call(token, cid, start=True)
            except SmartfloError as exc:
                # A session from an earlier sign-in (a token that lapsed without a logout) makes Smartflo answer "Agent is on a call."
                # The CRM has no open session for this agent, so end the old one and start again, once.
                if "on a call" not in str(exc).lower():
                    raise
                client.logout(token, cid)
                client.session_create(token, cid, sname)
                client.session_call(token, cid, start=True)
        except SmartfloError as exc:
            return bad(f"Signed in, but Smartflo would not start the session. {exc}", 502)
        s = DialerSession.objects.create(user=request.user, campaign=camp, token_enc=seal(token),
                                         token_expires_at=timezone.now() + timedelta(minutes=TOKEN_MINUTES))
        audit(request, "dialer_started", user=request.user, object_type="campaign", object_id=camp.pk,
              detail=camp.key + (f" (signed out of Smartflo campaign: {', '.join(left)[:120]})" if left else ""))
        # Rejoining the same day: only the customers not reached yet are cleared and sent again; the ones already spoken to stay as they are.
        rejoined = PushedLead.objects.filter(campaign=camp, pushed_on=timezone.localdate(), user=request.user).exists()
        if camp.per_agent:
            # A fresh list for the day: whatever earlier days left in the agent's own list goes, today's customers stay.
            today_accounts = set(PushedLead.objects.filter(campaign=camp, pushed_on=timezone.localdate(), user=request.user).values_list("loan__account_id", flat=True))
            purge_stale(client, route.smartflo_list_id, today_accounts)
        resent, warning, rest = 0, "", 0
        if rejoined:
            try:
                resent, sent, total, error, warning, rest = redial_unreached(camp, request.user, client)
            except SmartfloError as exc:
                sent, total, error = 0, 0, str(exc)[:200]
        else:
            sent, total, error = push_for_agent(camp, request.user, client)
        if sent or error:
            audit(request, "campaign_pushed", user=request.user, object_type="campaign", object_id=camp.pk,
                  detail=f"{camp.key}: {sent} of {total}" + (f" (including {resent} not reached earlier)" if resent else "") + (" (stopped on an error)" if error else ""))
        withdraw_absent_agents(camp, client, keep_user=request.user)
        return Response({"active": True, "campaign": {"key": camp.key, "label": camp.label}, "expires_at": s.token_expires_at, "left": left,
                         "push": {"sent": sent, "total": total, "error": error, "resent": resent, "warning": warning, "left": rest}})


class SessionPushView(APIView):
    """Send the agent's customers again (after a push error, or when new customers were allocated since starting)."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "dial"

    def post(self, request):
        s, _ = current_session(request.user)
        if not s:
            return bad("Start the campaign first.")
        if not enabled(s.campaign.account):
            return bad("The dialler is switched off on this server.")
        sent, total, error = push_for_agent(s.campaign, request.user, get_client(s.campaign.account))
        if sent or error:
            audit(request, "campaign_pushed", user=request.user, object_type="campaign", object_id=s.campaign_id,
                  detail=f"{s.campaign.key}: {sent} of {total}" + (" (stopped on an error)" if error else ""))
        return Response({"sent": sent, "total": total, "error": error})


LEAD_LOOKUPS = 40   # the lead list is shared and paged, so each customer is looked up by phone number; this caps the calls per click


def _lead_ids(client, list_id, rows):
    """Smartflo's own id (lead_id) for each of these leads, found by reading the list."""
    accts = {r["field_2"] for r in rows}
    nums = {last10(r["field_0"]) for r in rows}
    ids = []
    for n, r in enumerate(rows[:LEAD_LOOKUPS]):
        if n:
            sleep(0.2)                  # Smartflo's request limit is shared by every agent on the account; do not burst
        for d in walk_dicts(client.list_leads(list_id, number=r["field_0"])):
            if str(d.get("field_2", "")).strip() in accts or last10(str(d.get("field_0", ""))) in nums:
                lid = d.get("lead_id") or d.get("id")
                if lid not in (None, "") and str(lid) not in ids:
                    ids.append(str(lid))
    return ids


def _clear_leads(client, list_id, rows):
    """Remove these leads from the Smartflo list so they are sent as new. Smartflo's guide does not say what the bulk delete's `field` must
    hold (field_0 / field_2 are refused with 422), so, in order: the leads' own ids (bulk delete by lead_id, then one by one), then the list's
    column names. First way Smartflo accepts wins. Returns a warning, "" when cleared; the warning lists what Smartflo said to each try."""
    errors = []

    def attempt(label, fn):
        try:
            fn()
            return True
        except SmartfloError as exc:
            errors.append(f"{label}: {str(exc)[:90]}")
            return False

    read_ok = True
    try:
        ids = _lead_ids(client, list_id, rows)
    except SmartfloError as exc:
        ids, read_ok = [], False
        errors.append(f"read list: {str(exc)[:90]}")
    if ids:
        for field in ("lead_id", "id"):
            if attempt(f"delete by {field}", lambda f=field: client.delete_leads(list_id, f, ids)):
                return ""
        done = 0
        for lid in ids:
            if not attempt("delete one lead", lambda l=lid: client.delete_lead(l)):
                break
            done += 1
        if done == len(ids):
            return ""
        if done:
            partial = ClearWarning("Smartflo cleared only some of the old entries. " + "; ".join(errors))
            partial.partial = True       # some leads are already gone, so the send must go ahead or they would be lost
            return partial
    for field, values in (("Account ID", [r["field_2"] for r in rows]), ("Phone Number", [r["field_0"] for r in rows])):
        if attempt(f"delete by {field}", lambda f=field, v=values: client.delete_leads(list_id, f, v)):
            return ""
    if read_ok and not ids:
        return ""          # Smartflo answered and none of these customers is in the list (a list just made for the agent, or already cleared): nothing to clear
    return "Smartflo would not clear the old entries. They were sent again anyway. Smartflo said: " + "; ".join(errors)


class SessionRedialView(APIView):
    """Ring the customers not reached yet again now: clear just them from the Smartflo list and send them as new. Those already spoken to
    (or marked wrong number / call back later) are left alone, unlike 'from scratch' which resends everyone sent today."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "dial"

    def post(self, request):
        s, _ = current_session(request.user)
        if not s:
            return bad("Start the campaign first.")
        if not enabled(s.campaign.account):
            return bad("The dialler is switched off on this server.")
        resent, sent, total, error, warning, left = redial_unreached(s.campaign, request.user, get_client(s.campaign.account))
        audit(request, "campaign_redialled", user=request.user, object_type="campaign", object_id=s.campaign_id,
              detail=f"{s.campaign.key}: {resent} not reached put back, {sent} sent, {left} left" + (" (stopped on an error)" if error else ""))
        return Response({"resent": resent, "sent": sent, "total": total, "error": error, "warning": warning, "left": left})


class SessionResendView(APIView):
    """Start this agent's customers in Smartflo from scratch: remove the ones sent today from the Smartflo list, then send them again.
    Smartflo remembers which leads it has already dialled (and waits before retrying), so a customer tried earlier today would otherwise
    not be rung again."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "dial"

    def post(self, request):
        s, _ = current_session(request.user)
        if not s:
            return bad("Start the campaign first.")
        if not enabled(s.campaign.account):
            return bad("The dialler is switched off on this server.")
        client, today = get_client(s.campaign.account), timezone.localdate()
        mine = PushedLead.objects.filter(campaign=s.campaign, pushed_on=today, user=request.user)
        rows = [row for _pk, row in lead_pairs(Loan.objects.filter(pk__in=mine.values("loan_id")))]
        warning = _clear_leads(client, route_ids(s.campaign, request.user)[1], rows) if rows else ""
        mine.delete()
        sent, total, error = push_for_agent(s.campaign, request.user, client)
        audit(request, "campaign_resent", user=request.user, object_type="campaign", object_id=s.campaign_id,
              detail=f"{s.campaign.key}: {sent} of {total}" + (" (stopped on an error)" if error else ""))
        return Response({"sent": sent, "total": total, "error": error, "warning": warning})


DIAL_STATUS = {1: "New", 2: "Message played", 3: "DTMF pressed", 4: "No answer", 5: "DND", 6: "Busy", 7: "Congestion", 8: "Failed", 9: "Account DND"}
DIALER_STATUS = {0: "New (waiting to be dialled)", -1: "Undisposed", -2: "In account DND list", -3: "In public DND list", -4: "Emergency",
                 -5: "Call dropped", -6: "Channel limit reached", -7: "In account block list"}


def _num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


class SessionLeadsView(APIView):
    """What Smartflo itself says about this agent's customers in the campaign's list: dial status, tries. Customers by account id only."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "dial"

    def get(self, request):
        s, _ = current_session(request.user)
        if not s:
            return bad("Start the campaign first.")
        if not enabled(s.campaign.account):
            return bad("The dialler is switched off on this server.")
        queue = _queue(s, request.user)
        client, reply = get_client(s.campaign.account), []
        try:
            for l in queue[:LEAD_LOOKUPS]:
                if l.borrower_mobile:
                    reply.append(client.list_leads(route_ids(s.campaign, request.user)[1], number=last10(l.borrower_mobile)))
        except SmartfloError as exc:
            return bad(f"Smartflo would not show the list. {exc}", 502)
        by_acct = {l.account_id: l for l in queue}
        by_num = {last10(l.borrower_mobile): l for l in queue if l.borrower_mobile}
        seen, out = set(), []
        for d in walk_dicts(reply):
            acct, num = str(d.get("field_2", "")).strip(), last10(str(d.get("field_0", "")))
            loan = by_acct.get(acct) or by_num.get(num)
            if not loan or loan.pk in seen:
                continue
            seen.add(loan.pk)
            ds, dd = _num(d.get("dial_status")), _num(d.get("dialer_dial_status"))
            out.append({"account_id": loan.account_id, "borrower_name": loan.borrower_name,
                        "dial_status": DIAL_STATUS.get(ds, str(d.get("dial_status", ""))),
                        "dialer_status": DIALER_STATUS.get(dd, str(d.get("dialer_dial_status", ""))),
                        "call_count": d.get("call_count"), "retry_count": d.get("retry_count"), "picked": d.get("lead_picked")})
        missing = [l.account_id for l in queue if l.pk not in seen]
        return Response({"leads": out, "missing": missing})


class SessionStopView(APIView):
    def post(self, request):
        s, _ = current_session(request.user)
        if s:
            try:
                get_client(s.campaign.account).logout(unseal(s.token_enc), route_ids(s.campaign, s.user)[0])
            except SmartfloError:
                pass  # we still close our side; Smartflo logs the agent out when the token lapses
            now = timezone.now()
            DialerPause.objects.filter(session=s, ended_at__isnull=True).update(ended_at=now)
            s.ended_at, s.paused_at, s.pause_reason = now, None, ""
            s.save(update_fields=["ended_at", "paused_at", "pause_reason"])
            audit(request, "dialer_stopped", user=request.user, object_type="campaign", object_id=s.campaign_id)
            withdraw_leads(s.campaign, request.user, get_client(s.campaign.account))
        return Response({"active": False})


class PauseSerializer(serializers.Serializer):
    reason = serializers.ChoiceField(choices=[k for k, _ in PAUSE_REASONS])


class SessionPauseView(APIView):
    """The agent pauses the campaign (a break, a meeting, a fault): Smartflo stops ringing new customers, the agent stays signed in.
    Allowed at any moment, even mid-call (a running campaign keeps the agent on or between calls almost all the time): the call in progress finishes
    and its outcome is still logged as usual; only new customers stop. The reason is kept so a head can see where the time went."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "dial"

    def post(self, request):
        ser = PauseSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        reason = ser.validated_data["reason"]
        s, _ = current_session(request.user)
        if not s:
            return bad("Start the campaign first.")
        if s.paused_at:
            return bad("The campaign is already paused. Press Resume to carry on.")
        if not enabled(s.campaign.account):
            return bad("The dialler is switched off on this server.")
        busy = bool(s.on_call or (s.last_unique_id and not s.released))
        try:
            get_client(s.campaign.account).session_call(unseal(s.token_enc), route_ids(s.campaign, s.user)[0], start=False)
        except SmartfloError as exc:
            return bad(f"Smartflo would not pause the campaign. {exc}", 502)
        s.paused_at, s.pause_reason = timezone.now(), reason
        s.save(update_fields=["paused_at", "pause_reason"])
        DialerPause.objects.create(session=s, user=request.user, reason=reason)
        audit(request, "dialer_paused", user=request.user, object_type="campaign", object_id=s.campaign_id, detail=PAUSE_LABELS[reason])
        return Response({"paused": {"since": s.paused_at, "reason": reason, "label": PAUSE_LABELS[reason]}, "after_call": busy})


class SessionResumeView(APIView):
    """Carry on after a pause: Smartflo starts ringing the agent's customers again."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "dial"

    def post(self, request):
        s, expired = current_session(request.user)
        if not s:
            return bad("Your Smartflo session ran out while you were paused. Start the campaign again with your password." if expired else "Start the campaign first.")
        if not s.paused_at:
            return Response({"paused": None})
        if not enabled(s.campaign.account):
            return bad("The dialler is switched off on this server.")
        try:
            get_client(s.campaign.account).session_call(unseal(s.token_enc), route_ids(s.campaign, s.user)[0], start=True)
        except SmartfloError as exc:
            if "on a call" not in str(exc).lower():       # "Agent is on a call." = the session call is already running: nothing to restart
                return bad(f"Smartflo would not resume the campaign. {exc}", 502)
        now = timezone.now()
        DialerPause.objects.filter(session=s, ended_at__isnull=True).update(ended_at=now)
        reason = s.pause_reason
        s.paused_at, s.pause_reason = None, ""
        s.save(update_fields=["paused_at", "pause_reason"])
        audit(request, "dialer_resumed", user=request.user, object_type="campaign", object_id=s.campaign_id, detail=PAUSE_LABELS.get(reason, reason))
        return Response({"paused": None})


def _grant(user, loans):
    until = timezone.now() + timedelta(hours=ACCESS_HOURS)
    for loan in loans:
        n = CallAccess.objects.filter(user=user, loan=loan).update(expires_at=until)
        if not n:
            CallAccess.objects.create(user=user, loan=loan, expires_at=until)


def _match(number):
    m = "91" + number
    return list(Loan.objects.filter(ACTIVE_Q).filter(Q(borrower_mobile=m) | Q(alt_mobile=m)))


QUEUE_MAX = 300


def _queue(s, user):
    """This agent's customers sent to Smartflo today for this campaign, in the order they were sent (highest days past due first)."""
    ids = PushedLead.objects.filter(campaign=s.campaign, pushed_on=timezone.localdate(), user=user).values_list("loan_id", flat=True)
    return list(Loan.objects.filter(pk__in=list(ids)).order_by("-dpd", "account_id")[:QUEUE_MAX])


def _live_for_agent(s, user, profile, queue):
    """The agent's live calls. Smartflo's own filter by agent number first; if it shows nothing, every live call on the account, kept
    only where the customer is one of this agent's queue (a dialled call may not carry the agent's number until it is bridged).
    Returns (calls, unparsed, via, warning)."""
    client, warning = get_client(s.campaign.account), ""
    try:
        calls, unparsed = parse_live_calls(client.live_calls(unseal(s.token_enc), profile.agent_number if profile and profile.agent_number else None))
        if calls:
            return calls, unparsed, "agent", warning
    except SmartfloError as exc:
        warning, unparsed = str(exc), []
    mine = {last10(x) for loan in queue for x in (loan.borrower_mobile, loan.alt_mobile)} - {""}
    ext = (profile.agent_number if profile and profile.agent_number else "").strip()
    if not mine and not ext:
        return [], unparsed, "none", warning
    try:
        calls, more = parse_live_calls(client.live_calls(accounts.token_of(client), None))
    except SmartfloError as exc:
        return [], unparsed, "none", warning or str(exc)
    # Smartflo hands the next customer of the campaign's shared list to whichever agent is free, so the call may be to a colleague's customer.
    # A dialler call carries the agent's own extension as its source ("Extension-<agent number>"): that call is this agent's, whoever the customer is.
    calls = [c for c in calls if c["number"] in mine or (ext and ext in c.get("source", ""))]
    return calls, unparsed or more, ("account" if calls else "none"), warning if not calls else ""


AUTO_NOANSWER_SECONDS = int(getattr(settings, "DIALER_AUTO_NOANSWER_SECONDS", 20))


def _auto_no_answer(s, att, reason):
    """A call that ended with nobody to talk to: note "No answer" on the customer's timeline by itself, so the agent is not asked for an
    outcome. Only the timeline and the last-outcome fields change (never the CRM status or a promise), and only once per call, and not
    if the agent already saved an outcome for it."""
    loan = att.loan
    if loan is None or att.outcome_sent:
        return False
    if Activity.objects.filter(kind=Activity.Kind.DISPOSITION, loan=loan, user=s.user, created_at__gte=att.started_at).exists():
        return False
    now = timezone.now()
    Activity.objects.create(loan=loan, user=s.user, kind=Activity.Kind.DISPOSITION, disposition="no_answer", detail=f"Automatic: {reason}"[:300])
    Loan.objects.filter(pk=loan.pk).update(last_disposition="no_answer", last_disposition_at=now)
    audit(None, "disposition_auto", user=s.user, object_type="loan", object_id=loan.pk, detail=f"no_answer: {reason}"[:200])
    return True


def _track_attempts(s, calls, queue, now, reliable=True):
    """Remember each call Smartflo makes for this session, and when it connected and ended. A call that ended without ever connecting, or
    that the customer cut within AUTO_NOANSWER_SECONDS of being answered, is noted as "No answer" by itself (and Smartflo is told), so
    the agent is not held up. `reliable` is False when Smartflo's live list could not be read: then nothing is treated as ended."""
    by_number = {}
    for loan in queue:
        for x in (loan.borrower_mobile, loan.alt_mobile):
            if last10(x):
                by_number.setdefault(last10(x), loan)
    live_ids = set()
    for c in calls:
        live_ids.add(c["id"])
        phase = call_phase(c["state"])
        loan = by_number.get(c["number"])
        if loan is None:
            matches = _match(c["number"])
            loan = max(matches, key=lambda l: l.overdue_amount) if matches else None
        att, _ = DialAttempt.objects.get_or_create(session=s, call_id=c["id"], defaults={"loan": loan, "started_at": now, "state": phase,
                                                                                    "caller_id": accounts.campaign_caller_id(s.campaign), "account": s.campaign.account})
        if att.state == "ended":
            att.state, att.ended_at = phase, None
        if phase == "connected":
            att.state = "connected"
            att.connected_at = att.connected_at or now
        att.last_seen_at = now
        att.save()
    if not reliable:
        return
    for att in DialAttempt.objects.filter(session=s).exclude(state="ended").exclude(call_id__in=live_ids).select_related("loan"):
        att.state, att.ended_at = "ended", now
        att.save(update_fields=["state", "ended_at"])
        if att.connected_at is None:
            _auto_no_answer(s, att, "the customer did not answer")
            att.outcome_sent = True                      # nothing was said, so Smartflo needs no outcome for it
            att.save(update_fields=["outcome_sent"])
            if s.last_unique_id == att.call_id and not s.released:
                s.released = True
                s.save(update_fields=["released"])
            continue
        talked = int(((att.last_seen_at or now) - att.connected_at).total_seconds())
        if AUTO_NOANSWER_SECONDS and talked < AUTO_NOANSWER_SECONDS and _auto_no_answer(
                s, att, f"the call lasted only {talked} seconds after it was answered, so the customer did not speak"):
            _release(s, "no_answer", att)               # tell Smartflo too; if it refuses, the screen's poll tries again


def _queue_rows(s, user, queue, attempts):
    outcomes, autos = {}, set()
    for a in Activity.objects.filter(kind=Activity.Kind.DISPOSITION, user=user, created_at__gte=s.started_at,
                                     loan_id__in=[l.pk for l in queue]).order_by("created_at"):
        outcomes[a.loan_id] = a.disposition
        if a.detail.startswith("Automatic:"):
            autos.add(a.loan_id)
        else:
            autos.discard(a.loan_id)
    per_loan = {}
    for att in attempts:
        per_loan.setdefault(att.loan_id, []).append(att)
    rows = []
    for loan in queue:
        mine = per_loan.get(loan.pk, [])
        latest = mine[0] if mine else None            # attempts are newest first
        if latest and latest.state == "connected":
            code, text = "on_call", "On a call"
        elif latest and latest.state == "ringing":
            code, text = "calling", "Calling now"
        elif loan.pk in outcomes:
            code, text = "done", DISPOSITION_LABELS.get(outcomes[loan.pk], "Outcome saved") + (" (automatic)" if loan.pk in autos else "")
        elif latest and any(a.connected_at for a in mine):
            code, text = "outcome_pending", "Spoke · outcome not saved"
        elif latest:
            code, text = "no_answer", "Not answered"
        else:
            code, text = "waiting", "Waiting"
        rows.append({"id": loan.pk, "account_id": loan.account_id, "borrower_name": loan.borrower_name, "dpd": loan.dpd,
                     "overdue_amount": loan.overdue_amount, "status": code, "status_text": text, "attempts": len(mine),
                     "last_at": latest.started_at if latest else None})
    return rows


RELEASE_RETRY_SECONDS = 8   # how soon to try again when Smartflo refused an outcome for a call that has ended


def _retry_release(s, user):
    """The agent already saved an outcome in the CRM but Smartflo was not told (no Smartflo id for it then). Once an id exists, tell
    Smartflo now, so the agent does not have to save the outcome again. Makes no call to Smartflo while there is still no id."""
    recent = timezone.now() - timedelta(minutes=30)       # older ones are left alone: a call refused for good must not be retried all day
    # Only calls that have ended: Smartflo takes an outcome only for a finished call, and the moment the screen sees the end, this runs.
    pending = list(DialAttempt.objects.filter(session=s, state="ended", connected_at__isnull=False, outcome_sent=False,
                                              started_at__gte=recent).exclude(loan=None))
    for att in pending:
        code = (Activity.objects.filter(kind=Activity.Kind.DISPOSITION, user=user, loan_id=att.loan_id, created_at__gte=att.started_at)
                .order_by("-created_at").values_list("disposition", flat=True).first())
        if not code:
            continue
        acct = s.campaign.account
        if not _status_id(code, acct) and cache.add(f"dialer-outcome-ids-lookup-{acct}", 1, 300):
            _ensure_outcome_ids(acct)                # try to find the ids by itself, but not more often than every 5 minutes
        if _status_id(code, acct) and cache.add(f"dialer-release-{s.pk}-{att.pk}", 1, RELEASE_RETRY_SECONDS):
            _release(s, code, att)


class SessionView(APIView):
    """Polled by the Dialer screen. Shows who the agent is talking to, the agent's queue and what happened to each customer,
    and keeps the outcome pending until it is released."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "dial"

    def get(self, request):
        s, expired = current_session(request.user)
        if not s:
            return Response({"active": False, "expired": expired})
        p = _profile(request.user, s.campaign.account)
        if enabled(s.campaign.account):
            keep_fresh(s, get_client(s.campaign.account))
        out = {"active": True, "campaign": {"key": s.campaign.key, "label": s.campaign.label}, "expires_at": s.token_expires_at,
               "paused": ({"since": s.paused_at, "reason": s.pause_reason, "label": PAUSE_LABELS.get(s.pause_reason, "")} if s.paused_at else None),
               "call": None, "candidates": [], "current": None, "awaiting_outcome": False, "warning": "", "unparsed_fields": [],
               "queue": [], "stats": {}, "log": [], "live": {"seen": 0, "via": "none"}}
        now = timezone.now()
        queue = _queue(s, request.user)
        calls, unparsed, via, warning = _live_for_agent(s, request.user, p, queue)
        out["warning"], out["unparsed_fields"], out["live"] = warning, unparsed, {"seen": len(calls), "via": via}
        s.last_seen_at, s.on_call = now, bool(calls)
        s.save(update_fields=["last_seen_at", "on_call"])
        if calls:
            call = calls[0]
            matches = _match(call["number"])
            if call["id"] != s.last_unique_id:
                inq = next((l for l in queue if call["number"] in {last10(l.borrower_mobile), last10(l.alt_mobile)}), None)
                best = inq or (max(matches, key=lambda l: l.overdue_amount) if matches else None)
                s.last_unique_id, s.last_loan, s.released = call["id"], best, False
                s.save(update_fields=["last_unique_id", "last_loan", "released"])
                _grant(request.user, matches)
            out["call"] = {"state": call["state"], "phase": call_phase(call["state"]), "seconds": call["seconds"]}
            out["candidates"] = [{"id": m.pk, "account_id": m.account_id, "borrower_name": m.borrower_name} for m in matches] if len(matches) > 1 else []
        _track_attempts(s, calls, queue, now, reliable=not warning)
        _retry_release(s, request.user)
        s.refresh_from_db(fields=["released"])
        attempts = list(DialAttempt.objects.filter(session=s).select_related("loan"))
        out["queue"] = _queue_rows(s, request.user, queue, attempts)
        counts = defaultdict(int)
        for r in out["queue"]:
            counts[r["status"]] += 1
        out["stats"] = {"total": len(out["queue"]), "waiting": counts["waiting"], "calling": counts["calling"] + counts["on_call"],
                        "done": counts["done"], "no_answer": counts["no_answer"], "pending": counts["outcome_pending"]}
        for att in attempts[:12]:
            secs = int(((att.ended_at or now) - att.connected_at).total_seconds()) if att.connected_at else 0
            result = ("On a call" if att.state == "connected" else "Ringing" if att.state == "ringing"
                      else f"Spoke {secs // 60}:{secs % 60:02d}" if att.connected_at else "Not answered")
            out["log"].append({"id": att.pk, "at": att.started_at, "account_id": att.loan.account_id if att.loan else "",
                               "borrower_name": att.loan.borrower_name if att.loan else "", "result": result})
        if out["call"] and out["call"]["phase"] == "connected":
            live = next((a for a in attempts if a.state == "connected"), None)
            if live and live.connected_at:
                out["call"]["seconds"] = max(out["call"]["seconds"], int((now - live.connected_at).total_seconds()))
        out["awaiting_outcome"] = bool(s.last_unique_id and not s.released)
        if s.last_loan_id and (out["call"] or out["awaiting_outcome"]):
            loan = scoped(request.user, grants=True).filter(pk=s.last_loan_id).first()
            out["current"] = LoanSerializer(loan).data if loan else None
        return Response(out)


class SessionDismissView(APIView):
    """The call needs no outcome (nobody answered). Clears the pending state without telling Smartflo."""

    def post(self, request):
        s, _ = current_session(request.user)
        if s:
            s.released = True
            s.save(update_fields=["released"])
        return Response({"ok": True})


def _status_id(code, account="main"):
    """Smartflo's id for this outcome. If this outcome has none yet, borrow the id of a similar one (same group, then any 'Connected'
    outcome for a connected one, then any) so the agent is still released and the next customer is dialled. The CRM keeps the real outcome."""
    # Smartflo takes only the NUMERIC id for an outcome ("disposition_status must be a number"), never the short code.
    maps = {m.crm_code: str(m.smartflo_status_id).strip() for m in DispositionMap.objects.filter(account=account) if str(m.smartflo_status_id).strip().isdigit()}
    if maps.get(code):
        return maps[code]
    label, group, _st = DISPOSITIONS.get(code, ("", "", None))
    for pick in (lambda c: DISPOSITIONS[c][1] == group,
                 lambda c: label.startswith("Connected") and DISPOSITIONS[c][0].startswith("Connected"),
                 lambda c: True):
        for c, sid in maps.items():
            if c in DISPOSITIONS and pick(c):
                return sid
    return None


def _ensure_outcome_ids(account="main"):
    """No outcome has a Smartflo id yet (nobody ran Campaigns, Setup, Call outcomes). Make or find the 'CRM call outcomes' list in Smartflo and
    save every id, so the agent is not stuck. Safe to repeat: it finds what already exists. Returns a short note about what went wrong, if anything."""
    try:
        res = smartflo_setup.provision_outcomes(get_client(account), account)
        return " ".join(x for x in res.get("steps", []) if "Could not read" in x or "does not show" in x)[:400]
    except Exception as exc:       # never let set-up trouble hide the real message
        return str(exc)[:200]


def _pending_attempt(s, loan_id):
    """The call this customer's outcome belongs to: the latest answered call to them in this session that Smartflo has not been told about.
    Smartflo can dial the next customer the moment a call ends, so the live call is not necessarily the one the agent is writing up."""
    return (DialAttempt.objects.filter(session=s, loan_id=loan_id, connected_at__isnull=False, outcome_sent=False)
            .order_by("-started_at", "-id").first())


def _release(s, code, att=None):
    """Tell Smartflo the outcome of one call (`att`, else the session's last call). Returns (ok, warning)."""
    acct = s.campaign.account
    sid = _status_id(code, acct)
    note = ""
    if not sid:
        note = _ensure_outcome_ids(acct)
        sid = _status_id(code, acct)
    if not sid:
        return False, (f"Saved in the CRM, but Smartflo has no number for “{DISPOSITION_LABELS.get(code, code)}” yet, so the dialler was not told. "
                       f"An Admin must enter the outcome numbers under Campaigns, Setup, Call outcomes. {note}").strip()
    call_id = att.call_id if att else s.last_unique_id
    try:
        get_client(s.campaign.account).disposition(unseal(s.token_enc), call_id, sid)
    except SmartfloError as exc:
        return False, f"Saved in the CRM, but Smartflo did not take the outcome. {exc}"
    if att is None:
        att = DialAttempt.objects.filter(session=s, call_id=call_id).first()
    if att and not att.outcome_sent:
        att.outcome_sent = True
        att.save(update_fields=["outcome_sent"])
    if call_id == s.last_unique_id:             # an older call written up while a newer one is live must not clear the newer call's pending state
        s.released = True
        s.save(update_fields=["released"])
    return True, ""


class SessionOutcomeView(APIView):
    """Save the outcome in the CRM (same rules as the normal outcome form), then release the agent in Smartflo."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "dial"

    def post(self, request, pk):
        resp = DispositionView().post(request, pk)
        if resp.status_code != 200:
            return resp
        s, _ = current_session(request.user)
        released, warning = True, ""
        if s:
            att = _pending_attempt(s, pk)
            if att and att.state != "ended" and _status_id(request.data.get("code"), s.campaign.account):
                # Still on the call: Smartflo takes an outcome only for a finished call. The screen's next check sends it the moment the call ends.
                released, warning = False, "Outcome saved. Smartflo will be told as soon as the call ends."
            elif att:
                released, warning = _release(s, request.data.get("code"), att)
            elif s.last_unique_id and not s.released and s.last_loan_id in (None, pk):
                released, warning = _release(s, request.data.get("code"))
        return Response({"loan": resp.data, "released": released, "warning": warning})


class SessionReleaseView(APIView):
    """Retry telling Smartflo the outcome (after a warning)."""

    def post(self, request):
        s, _ = current_session(request.user)
        code = request.data.get("code")
        if not s or not s.last_unique_id or code not in DISPOSITIONS:
            return bad("Nothing to release.")
        try:
            loan_id = int(request.data.get("loan") or s.last_loan_id or 0)
        except (TypeError, ValueError):
            loan_id = 0
        ok, warning = _release(s, code, _pending_attempt(s, loan_id) if loan_id else None)
        return Response({"released": ok, "warning": warning})


# ------------------------------------------------------------------ the head's live view
IDLE_SECONDS = 30  # an agent whose Dialer screen has not checked in for this long is shown as idle


class LiveView(APIView):
    """Head or Admin: how each campaign is going today, who is dialling right now, and the latest outcomes.
    Built from what the CRM already knows (pushes, outcomes, the agents' Dialer screens), so it makes no calls to Smartflo.
    Customers are shown by account id and name only, never phone numbers."""

    permission_classes = [IsHead]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "dial"

    def get(self, request):
        now = timezone.now()
        today = timezone.localdate()
        start = timezone.make_aware(datetime.combine(today, time.min))
        pushed = defaultdict(set)
        for cid, lid in PushedLead.objects.filter(pushed_on=today).values_list("campaign_id", "loan_id"):
            pushed[cid].add(lid)
        outcomes = defaultdict(set)  # loan -> outcome codes logged today
        all_loans = set().union(*pushed.values()) if pushed else set()
        for lid, code in Activity.objects.filter(kind=Activity.Kind.DISPOSITION, created_at__gte=start, loan_id__in=all_loans).values_list("loan_id", "disposition"):
            outcomes[lid].add(code)
        camps = []
        for c in Campaign.objects.filter(team="collections"):
            ids = pushed.get(c.pk, set())
            called = [l for l in ids if l in outcomes]
            camps.append({
                "key": c.key, "label": c.label, "active": c.active, "custom": c.custom,
                "waiting": campaign_loans(c).count(), "pushed_today": len(ids), "called": len(called),
                "connected": sum(1 for l in called if outcomes[l] & CONNECTED),
                "promises": sum(1 for l in called if "ptp_given" in outcomes[l]),
                "paid": sum(1 for l in called if "paid_today" in outcomes[l]),
            })
        agents = []
        sessions = DialerSession.objects.filter(ended_at__isnull=True, token_expires_at__gt=now, campaign__team="collections").select_related("user", "campaign", "last_loan")
        calls_today = {u: n for u, n in Activity.objects.filter(kind=Activity.Kind.DISPOSITION, created_at__gte=start)
                       .values_list("user_id").annotate(n=Count("id"))}
        for s in sessions.order_by("started_at"):
            seen = s.last_seen_at and (now - s.last_seen_at).total_seconds() <= IDLE_SECONDS
            state = "paused" if s.paused_at else "on_call" if (seen and s.on_call) else "waiting" if seen else "idle"
            agents.append({"name": s.user.name, "campaign": s.campaign.label, "started_at": s.started_at, "state": state,
                           "paused_since": s.paused_at, "pause_reason": PAUSE_LABELS.get(s.pause_reason, "") if s.paused_at else "",
                           "account_id": s.last_loan.account_id if (state == "on_call" and s.last_loan) else "",
                           "borrower_name": s.last_loan.borrower_name if (state == "on_call" and s.last_loan) else "",
                           "outcomes_today": calls_today.get(s.user_id, 0)})
        feed = []
        for a in (Activity.objects.filter(kind=Activity.Kind.DISPOSITION, created_at__gte=start)
                  .select_related("loan", "user").order_by("-created_at", "-id")[:40]):
            feed.append({"at": a.created_at, "agent": a.user.name if a.user else "", "account_id": a.loan.account_id,
                         "borrower_name": a.loan.borrower_name, "outcome": DISPOSITION_LABELS.get(a.disposition, a.disposition),
                         "connected": a.disposition in CONNECTED})
        return Response({"as_of": now, "enabled": enabled(), "campaigns": camps, "agents": agents, "feed": feed})


# ------------------------------------------------------------------ click to call
class CallSerializer(serializers.Serializer):
    loan_id = serializers.IntegerField()
    which = serializers.ChoiceField(choices=["borrower", "alt", "ref1", "ref2"])


class CallView(APIView):
    """Place one call from the account screen. The number goes server-to-server to Smartflo and never to the browser."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "dial"

    def post(self, request):
        ser = CallSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        if not enabled():
            return bad("The dialler is switched off on this server.")
        if not in_window():
            return bad(f"Calling is only allowed between {CALL_START_HOUR:02d}:00 and {CALL_END_HOUR:02d}:00.")
        s, _ = current_session(request.user)
        acct = s.campaign.account if s else accounts.MAIN     # inside a session the call goes through the account the agent is signed in to
        p = _profile(request.user, acct)
        if not (p and p.agent_number):
            return bad("Your Smartflo agent number is not set up yet. Ask the Admin to add it under Campaigns, Setup.")
        loan = get_object_or_404(scoped(request.user, grants=True), pk=d["loan_id"])
        if loan.operational_status.strip().lower() not in ("0", "active"):
            return bad("This account is closed.")
        number = normalise_mobile(loan.number_for(d["which"]))
        if not number:
            return bad("There is no valid mobile number for that contact.")
        token = unseal(s.token_enc) if s else accounts.token(acct)
        try:
            get_client(acct).click_to_call(token, p.agent_number, number[2:], in_session=bool(s))
        except SmartfloError as exc:
            hint = " Stop the campaign on your Dialer screen to place an ordinary call." if s else ""
            return bad(str(exc) + hint, 502)
        label = {"borrower": "borrower", "alt": "borrower's second number", "ref1": "reference 1", "ref2": "reference 2"}[d["which"]]
        Activity.objects.create(loan=loan, user=request.user, kind=Activity.Kind.CALL, detail=f"Call placed to {label}")
        audit(request, "call_placed", user=request.user, object_type="loan", object_id=loan.pk, detail=d["which"])
        return Response({"ok": True})


def _live_call_for(request, loan):
    """The agent's live call that is to one of this account's numbers, or None. Raises ValueError(message) when we cannot look."""
    if not enabled():
        raise ValueError("The dialler is switched off on this server.")
    s, _ = current_session(request.user)
    acct = s.campaign.account if s else accounts.MAIN
    p = _profile(request.user, acct)
    if not (p and p.agent_number):
        raise ValueError("Your Smartflo agent number is not set up yet.")
    token = unseal(s.token_enc) if s else accounts.token(acct)
    mine = {last10(loan.number_for(k)) for k in ("borrower", "alt", "ref1", "ref2")} - {""}
    calls, _ = parse_live_calls(get_client(acct).live_calls(token, p.agent_number))
    call = next((c for c in calls if c["number"] in mine), None)
    if call is None and s:      # a dialled call may not carry the agent's number yet: look at the account's live calls for this agent's customers
        calls = _live_for_agent(s, request.user, p, _queue(s, request.user))[0]
        call = next((c for c in calls if c["number"] in mine), None)
    return token, call


class CallStatusView(APIView):
    """Is the agent's call on this account ringing, connected, or over? Never returns a phone number or a call id."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "dial"

    def get(self, request):
        try:
            loan_id = int(request.query_params.get("loan"))
        except (TypeError, ValueError):
            return bad("Give the loan id.")
        loan = get_object_or_404(scoped(request.user, grants=True), pk=loan_id)
        try:
            _, call = _live_call_for(request, loan)
        except ValueError as exc:
            return bad(str(exc))
        except SmartfloError as exc:
            return bad(str(exc), 502)
        if call is None:
            return Response({"state": "none", "seconds": 0})
        return Response({"state": call_phase(call["state"]), "seconds": call["seconds"]})


class CallHangupView(APIView):
    """End the agent's live call on this account. The call id comes from Smartflo's own live list, never from the browser."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "dial"

    def post(self, request):
        try:
            loan_id = int(request.data.get("loan_id"))
        except (TypeError, ValueError):
            return bad("Give the loan id.")
        loan = get_object_or_404(scoped(request.user, grants=True), pk=loan_id)
        try:
            token, call = _live_call_for(request, loan)
            if call is None:
                return bad("There is no live call on this account.")
            sess, _ = current_session(request.user)
            get_client(sess.campaign.account if sess else accounts.MAIN).hangup(token, call["id"])
        except ValueError as exc:
            return bad(str(exc))
        except SmartfloError as exc:
            return bad(f"{exc} End the call on your phone instead.", 502)
        audit(request, "call_ended", user=request.user, object_type="loan", object_id=loan.pk)
        return Response({"ok": True})
