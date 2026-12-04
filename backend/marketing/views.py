"""Marketing Head screens: team and agent numbers, who works which campaign, the abandoned-application list, and the two campaigns."""
import csv

from django.db.models import Count, Exists, IntegerField, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts.models import Role, User, audit
from accounts.permissions import IsMktHead
from dialer import views as dv
from dialer.smartflo import SmartfloError
from loans.csvio import safe_cell
from loans.pagination import Page
from loans.views import _int_param

from . import services
from .los import REASONS
from .models import AgentCampaign, LosLead, MarketingCall, Outcome, TargetSetting
from .serializers import call_row, lead_data


class HeadView(APIView):
    permission_classes = [IsMktHead]
    allow_marketing = True
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "admin"


def _period(request):
    return services.period_range(request.query_params.get("period", "today"))


def _agent_rows(start, end, now=None):
    nums = services.agent_numbers(start, end, now)
    targets = {t.agent_id: t for t in TargetSetting.objects.all()}
    live = {r["id"]: r for r in services.live_board(now)}
    assign = services.assignments()
    rows = []
    for u in services.marketing_agents().order_by("name"):
        n = nums.get(u.pk, {})
        t = targets.get(u.pk)
        dials, connected = n.get("dials", 0), n.get("connected", 0)
        rows.append({"id": u.pk, "name": u.name, "state": live.get(u.pk, {}).get("state", "offline"), "campaign": assign.get(u.pk, ""),
                     "dials": dials, "connected": connected, "connect_rate": round(100 * connected / dials) if dials else 0,
                     "talk_seconds": n.get("talk_seconds", 0), "avg_talk": int(n.get("talk_seconds", 0) / connected) if connected else 0,
                     "spoken": n.get("spoken", 0), "will_complete": n.get("will_complete", 0), "call_backs": n.get("call_backs", 0),
                     "needs_help": n.get("needs_help", 0), "not_interested": n.get("not_interested", 0),
                     "available_seconds": n.get("available_seconds", 0), "break_seconds": n.get("break_seconds", 0),
                     "target_dials": t.dials if t else 40, "target_talks": t.talks if t else 15})
    return rows


def _campaign_card(key, camp, now=None):
    return {"key": key, "dialler_key": camp.key, "label": camp.label, "running": bool(camp.active), "configured": camp.configured, "caller_id": camp.caller_id,
            "waiting": services.pool(key, now).count(), "in_list": LosLead.objects.filter(campaign=key, in_pool=True).count(),
            "last_pushed_at": camp.last_pushed_at, "last_pushed_count": camp.last_pushed_count,
            "smartflo_campaign_id": camp.smartflo_campaign_id, "smartflo_list_id": camp.smartflo_list_id,
            "agents": AgentCampaign.objects.filter(campaign=key, agent__is_active=True).count()}


class OverviewView(HeadView):
    """Today (or the week, or the month) for the whole team: the numbers, who is on a call right now, each campaign's pool, and the last two weeks."""

    def get(self, request):
        now = timezone.now()
        start, end, label = _period(request)
        nums = services.agent_numbers(start, end, now)
        return Response({"as_of": now, "period": label, "totals": services.totals(nums), "live": services.live_board(now),
                         "campaigns": [_campaign_card(k, c, now) for k, c in services.campaigns()],
                         "trend": services.trend(14, now), "agents": _agent_rows(start, end, now)})


class AgentsView(HeadView):
    def get(self, request):
        start, end, label = _period(request)
        rows = _agent_rows(start, end)
        return Response({"period": label, "agents": rows, "totals": services.totals(services.agent_numbers(start, end)),
                         "campaigns": [{"key": k, "label": LosLead.Campaign(k).label} for k in services.KEYS]})


class AgentDetailView(HeadView):
    """One agent's calls in the period, newest first."""

    def get(self, request, pk):
        agent = get_object_or_404(User, pk=pk, role=Role.MKT_AGENT)
        start, end, label = _period(request)
        rows = MarketingCall.objects.filter(agent=agent, called_at__gte=start, called_at__lte=end).select_related("agent", "lead")[:200]
        mine = [r for r in _agent_rows(start, end) if r["id"] == agent.pk]
        return Response({"period": label, "agent": {"id": agent.pk, "name": agent.name}, "numbers": mine[0] if mine else None,
                         "calls": [call_row(c) for c in rows]})


class CallsView(HeadView):
    """Calling MIS: every Marketing call outcome, with filters; paginated."""

    def get(self, request):
        p = request.query_params
        start, end, _label = _period(request)
        qs = MarketingCall.objects.filter(called_at__gte=start, called_at__lte=end).select_related("agent", "lead")
        if p.get("agent"):
            qs = qs.filter(agent_id=_int_param(p, "agent"))
        if p.get("outcome"):
            qs = qs.filter(outcome=p["outcome"])
        if p.get("campaign"):
            qs = qs.filter(lead__campaign=p["campaign"])
        page = Page()
        rows = page.paginate_queryset(qs, request)
        return page.get_paginated_response([call_row(c) for c in rows])


class TargetSerializer(serializers.Serializer):
    dials = serializers.IntegerField(min_value=0, max_value=1000)
    talks = serializers.IntegerField(min_value=0, max_value=1000)


class TargetView(HeadView):
    def put(self, request, pk):
        agent = get_object_or_404(User, pk=pk, role=Role.MKT_AGENT)
        ser = TargetSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        t, _ = TargetSetting.objects.update_or_create(agent=agent, defaults=ser.validated_data)
        audit(request, "mkt_target_changed", user=request.user, object_type="user", object_id=agent.pk, detail=f"dials {t.dials}, talks {t.talks}")
        return Response({"dials": t.dials, "talks": t.talks})


# ------------------------------------------------------------------------------------------------ who works which campaign
class AssignSerializer(serializers.Serializer):
    campaign = serializers.ChoiceField(choices=services.KEYS)


class AssignView(HeadView):
    """Put an agent on a campaign, or move them to the other one. An agent signed in to a different campaign is signed out of it (Smartflo allows
    one campaign at a time), and signs in to the new one with a fresh 'Go available'."""

    throttle_scope = "dial"

    def put(self, request, pk):
        agent = get_object_or_404(User, pk=pk, role=Role.MKT_AGENT, is_active=True)
        ser = AssignSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        key = ser.validated_data["campaign"]
        old = services.assigned_key(agent)
        signed_out = False
        if old != key:
            s, _ = dv.current_session(agent)
            if s:
                try:
                    dv.get_client().logout(dv.unseal(s.token_enc), s.campaign.smartflo_campaign_id)
                except SmartfloError:
                    pass
                s.ended_at = timezone.now()
                s.save(update_fields=["ended_at"])
                from .agent import _open_status
                _open_status(agent, None)
                signed_out = True
        AgentCampaign.objects.update_or_create(agent=agent, defaults={"campaign": key, "updated_by": request.user})
        audit(request, "mkt_agent_assigned", user=request.user, object_type="user", object_id=agent.pk, detail=f"{old or 'none'} -> {key}")
        return Response({"agent": agent.pk, "campaign": key, "signed_out": signed_out})


# ------------------------------------------------------------------------------------------------ the abandoned-application list
def leads_qs(p):
    last = MarketingCall.objects.filter(lead=OuterRef("pk")).order_by("-called_at", "-id")
    total = MarketingCall.objects.filter(lead=OuterRef("pk")).values("lead").annotate(c=Count("pk")).values("c")[:1]
    qs = LosLead.objects.annotate(last_outcome=Subquery(last.values("outcome")[:1]), last_called=Subquery(last.values("called_at")[:1]),
                                  calls_total=Coalesce(Subquery(total, output_field=IntegerField()), Value(0)))
    if p.get("in_pool", "1") != "0":
        qs = qs.filter(in_pool=True)
    if p.get("campaign") in services.KEYS:
        qs = qs.filter(campaign=p["campaign"])
    if p.get("reason") in REASONS:
        qs = qs.filter(reason=p["reason"])
    if p.get("q"):
        q = p["q"].strip()
        qs = qs.filter(Q(application_id__icontains=q) | Q(name__icontains=q))
    if p.get("called") == "today":
        qs = qs.filter(Exists(MarketingCall.objects.filter(lead=OuterRef("pk"), called_at__gte=services.day_start())))
    elif p.get("called") == "never":
        qs = qs.filter(calls_total=0)
    return services.order_by_journey(qs)


def lead_row(lead):
    return {**lead_data(lead), "last_outcome": lead.last_outcome, "last_outcome_label": dict(Outcome.choices).get(lead.last_outcome, ""),
            "last_called": lead.last_called, "calls_total": lead.calls_total}


class LeadsView(HeadView):
    """The abandoned applications Marketing may call. Mobile numbers are masked."""

    def get(self, request):
        page = Page()
        rows = page.paginate_queryset(leads_qs(request.query_params), request)
        return page.get_paginated_response([lead_row(l) for l in rows])


class LeadDetailView(HeadView):
    def get(self, request, pk):
        lead = get_object_or_404(LosLead, pk=pk)
        calls = MarketingCall.objects.filter(lead=lead).select_related("agent", "lead")[:30]
        return Response({"lead": lead_data(lead), "calls": [call_row(c) for c in calls]})


class LeadsExportView(HeadView):
    """The list as a CSV with masked numbers. Every download is logged."""

    throttle_scope = "export"

    def get(self, request):
        qs = leads_qs(request.query_params)
        audit(request, "mkt_list_downloaded", user=request.user, detail=f"{qs.count()} rows")
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = 'attachment; filename="marketing-abandoned-applications.csv"'
        w = csv.writer(resp)
        w.writerow(["Application", "Customer", "Mobile (masked)", "Campaign", "Stopped at", "Last activity", "Last Marketing outcome", "Marketing calls"])
        for l in qs[:20000]:
            w.writerow([safe_cell(x) for x in [l.application_id, l.name, lead_data(l)["mobile"], l.get_campaign_display(), lead_data(l)["reason_label"],
                                               l.last_activity, dict(Outcome.choices).get(l.last_outcome, ""), l.calls_total]])
        return resp


# ------------------------------------------------------------------------------------------------ the campaigns
class CampaignSerializer(serializers.Serializer):
    active = serializers.BooleanField(required=False)
    caller_id = serializers.RegexField(r"^\d{0,20}$", required=False, allow_blank=True, error_messages={"invalid": "Digits only."})


def _key(key):
    if key not in services.KEYS:
        from rest_framework.exceptions import NotFound
        raise NotFound("No such campaign.")
    return key


class CampaignsView(HeadView):
    def get(self, request):
        return Response({"campaigns": [_campaign_card(k, c) for k, c in services.campaigns()], "enabled": dv.enabled(),
                         "max_attempts_per_day": services.MAX_ATTEMPTS_PER_DAY, "window": "08:00-19:00"})


class CampaignView(HeadView):
    def put(self, request, key):
        camp = services.campaign(_key(key))
        ser = CampaignSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        changes = []
        if "caller_id" in d and d["caller_id"] != camp.caller_id:
            camp.caller_id = d["caller_id"]
            changes.append("caller ID")
        if "active" in d:
            if d["active"] and not camp.configured:
                return dv.bad("The campaign is not connected to Smartflo yet. Ask the Admin to create it first.")
            if d["active"] != camp.active:
                camp.active = d["active"]
                changes.append("started" if camp.active else "paused")
        camp.updated_by = request.user
        camp.save()
        if changes:
            audit(request, "mkt_campaign_changed", user=request.user, object_type="campaign", object_id=camp.pk, detail=", ".join(changes))
        return Response(_campaign_card(key, camp))


class CampaignRefreshView(HeadView):
    """Put today's leads that are not in the Smartflo list yet into it."""

    throttle_scope = "dial"

    def post(self, request, key):
        camp = services.campaign(_key(key))
        if not dv.enabled():
            return dv.bad("The dialler is switched off on this server.")
        if not camp.configured:
            return dv.bad("The campaign is not connected to Smartflo yet. Ask the Admin to create it first.")
        sent, total, error = services.push_pool(key, dv.get_client(), by=request.user)
        audit(request, "mkt_list_refreshed", user=request.user, object_type="campaign", object_id=camp.pk, detail=f"{sent} of {total}" + (" (stopped on an error)" if error else ""))
        return Response({"sent": sent, "total": total, "error": error, "campaign": _campaign_card(key, camp)})


class RingingView(HeadView):
    """Customers being rung right now (Smartflo shows no agent for a call that has not been answered). Light enough to poll every few seconds."""

    def get(self, request):
        return Response({"ringing": services.ringing_now()})


class CampaignRoutingView(HeadView):
    """What happens next, per campaign: the next five leads and which free agents of that campaign would get them. Nothing is dialled."""

    def get(self, request):
        board = services.live_board()
        out = []
        for key, camp in services.campaigns():
            free = [r for r in board if r["state"] == "available" and r["campaign"] == key]
            nxt = list(services.pool(key)[:5])
            out.append({"key": key, "label": camp.label, "free_agents": [r["name"] for r in free],
                        "next": [{"application_id": l.application_id, "customer_name": l.name, "reason_label": REASONS.get(l.reason, l.reason),
                                  "goes_to": free[i % len(free)]["name"] if free else ""} for i, l in enumerate(nxt)]})
        return Response({"campaigns": out})
