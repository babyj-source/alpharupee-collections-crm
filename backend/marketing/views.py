"""Marketing Head screens: team and agent numbers, the overdue customer list, payment links in bulk, and the campaign."""
import csv
from datetime import timedelta

from django.db.models import Count, DecimalField, Exists, ExpressionWrapper, F, IntegerField, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts.models import Role, User, audit
from accounts.permissions import IsAdmin, IsMarketing, IsMktHead
from dialer import views as dv
from dialer.models import DialAttempt
from dialer.pools import RULE_DEFAULTS, clean_rules
from dialer.smartflo import SmartfloError
from loans.csvio import safe_cell
from loans.models import ACTIVE_Q, Loan
from loans.pagination import Page
from loans.views import _int_param
from messaging.models import MessageLog, WhatsappMessage
from messaging.service import SendRefused, send_sms_for_loan
from messaging.whatsapp import send_whatsapp_for_loan
from payments.models import PaymentLink

from . import services
from .models import MarketingCall, Outcome, TargetSetting
from .serializers import CustomerSerializer, call_row


class HeadView(APIView):
    permission_classes = [IsMktHead]
    allow_marketing = True
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "admin"


def _period(request):
    start, end, label = services.period_range(request.query_params.get("period", "today"))
    return start, end, label


def _agent_rows(start, end, now=None):
    nums = services.agent_numbers(start, end, now)
    targets = {t.agent_id: t for t in TargetSetting.objects.all()}
    live = {r["id"]: r for r in services.live_board(now)}
    rows = []
    for u in services.marketing_agents().order_by("name"):
        n = nums.get(u.pk, {})
        t = targets.get(u.pk)
        dials, connected = n.get("dials", 0), n.get("connected", 0)
        rows.append({"id": u.pk, "name": u.name, "state": live.get(u.pk, {}).get("state", "offline"),
                     "dials": dials, "connected": connected, "connect_rate": round(100 * connected / dials) if dials else 0,
                     "talk_seconds": n.get("talk_seconds", 0), "avg_talk": int(n.get("talk_seconds", 0) / connected) if connected else 0,
                     "promises": n.get("promises", 0), "promise_amount": n.get("promise_amount", 0), "links": n.get("links", 0),
                     "paid_links": n.get("paid_links", 0), "recovered": n.get("recovered", 0),
                     "available_seconds": n.get("available_seconds", 0), "break_seconds": n.get("break_seconds", 0),
                     "target_dials": t.dials if t else 40, "target_recovered": float(t.recovered) if t else 8000.0})
    return rows


class OverviewView(HeadView):
    """Today (or the week, or the month) for the whole team: the numbers, who is on a call right now, the pool, and the last two weeks."""

    def get(self, request):
        now = timezone.now()
        start, end, label = _period(request)
        nums = services.agent_numbers(start, end, now)
        camp = services.campaign()
        waiting = services.pool(camp, now).count()
        return Response({
            "as_of": now, "period": label, "totals": services.totals(nums), "live": services.live_board(now),
            "campaign": {"label": camp.label, "running": bool(camp.active), "configured": camp.configured, "caller_id": camp.caller_id,
                         "waiting": waiting, "last_pushed_at": camp.last_pushed_at, "last_pushed_count": camp.last_pushed_count},
            "trend": services.trend(14, now), "agents": _agent_rows(start, end, now),
        })


class AgentsView(HeadView):
    def get(self, request):
        start, end, label = _period(request)
        rows = _agent_rows(start, end)
        return Response({"period": label, "agents": rows, "totals": services.totals(services.agent_numbers(start, end))})


class AgentDetailView(HeadView):
    """One agent's calls in the period, newest first."""

    def get(self, request, pk):
        agent = get_object_or_404(User, pk=pk, role=Role.MKT_AGENT)
        start, end, label = _period(request)
        rows = MarketingCall.objects.filter(agent=agent, called_at__gte=start, called_at__lte=end).select_related("agent", "loan")[:200]
        mine = [r for r in _agent_rows(start, end) if r["id"] == agent.pk]
        return Response({"period": label, "agent": {"id": agent.pk, "name": agent.name}, "numbers": mine[0] if mine else None,
                         "calls": [call_row(c) for c in rows]})


class CallsView(HeadView):
    """Calling MIS: every Marketing call outcome, with filters; paginated."""

    def get(self, request):
        p = request.query_params
        start, end, _label = _period(request)
        qs = MarketingCall.objects.filter(called_at__gte=start, called_at__lte=end).select_related("agent", "loan")
        if p.get("agent"):
            qs = qs.filter(agent_id=_int_param(p, "agent"))
        if p.get("outcome"):
            qs = qs.filter(outcome=p["outcome"])
        page = Page()
        rows = page.paginate_queryset(qs, request)
        return page.get_paginated_response([call_row(c) for c in rows])


class TargetSerializer(serializers.Serializer):
    dials = serializers.IntegerField(min_value=0, max_value=1000)
    recovered = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=0)


class TargetView(HeadView):
    def put(self, request, pk):
        agent = get_object_or_404(User, pk=pk, role=Role.MKT_AGENT)
        ser = TargetSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        t, _ = TargetSetting.objects.update_or_create(agent=agent, defaults=ser.validated_data)
        audit(request, "mkt_target_changed", user=request.user, object_type="user", object_id=agent.pk, detail=f"dials {t.dials}, recovered {t.recovered}")
        return Response({"dials": t.dials, "recovered": float(t.recovered)})


# ------------------------------------------------------------------------------------------------ overdue customers
OVERDUE = ExpressionWrapper(F("demand_due") + F("fee_due"), output_field=DecimalField(max_digits=16, decimal_places=2))


def customers_qs(p):
    last = MarketingCall.objects.filter(loan=OuterRef("pk")).order_by("-called_at", "-id")
    today_start = services.day_start()
    total = MarketingCall.objects.filter(loan=OuterRef("pk")).values("loan").annotate(c=Count("pk")).values("c")[:1]
    qs = (Loan.objects.filter(ACTIVE_Q).annotate(_od=OVERDUE).filter(_od__gt=0)
          .annotate(last_outcome=Subquery(last.values("outcome")[:1]), last_called=Subquery(last.values("called_at")[:1]),
                    calls_total=Coalesce(Subquery(total, output_field=IntegerField()), Value(0))))
    if p.get("dpd_min"):
        qs = qs.filter(dpd__gte=_int_param(p, "dpd_min"))
    if p.get("dpd_max"):
        qs = qs.filter(dpd__lte=_int_param(p, "dpd_max"))
    if p.get("min_overdue"):
        qs = qs.filter(_od__gte=_int_param(p, "min_overdue"))
    if p.get("product"):
        qs = qs.filter(product_code__iexact=p["product"].strip())
    if p.get("q"):
        q = p["q"].strip()
        qs = qs.filter(Q(account_id__icontains=q) | Q(borrower_name__icontains=q))
    if p.get("called") == "today":
        qs = qs.filter(Exists(MarketingCall.objects.filter(loan=OuterRef("pk"), called_at__gte=today_start)))
    elif p.get("called") == "never":
        qs = qs.filter(calls_total=0)
    return qs.order_by("-dpd", "account_id")


def customer_row(loan):
    return {**CustomerSerializer(loan).data, "last_outcome": loan.last_outcome, "last_outcome_label": dict(Outcome.choices).get(loan.last_outcome, ""),
            "last_called": loan.last_called, "calls_total": loan.calls_total}


class CustomersView(HeadView):
    """All overdue customers. The mobile number is masked; the Head can reveal one (logged)."""

    def get(self, request):
        page = Page()
        rows = page.paginate_queryset(customers_qs(request.query_params), request)
        return page.get_paginated_response([customer_row(l) for l in rows])


class CustomerDetailView(HeadView):
    def get(self, request, pk):
        loan = get_object_or_404(Loan, pk=pk)
        calls = MarketingCall.objects.filter(loan=loan).select_related("agent", "loan")[:30]
        sms = MessageLog.objects.filter(loan=loan).select_related("sent_by")[:20]
        wa = WhatsappMessage.objects.filter(loan=loan, direction="out").select_related("sent_by")[:20]
        links = PaymentLink.objects.filter(loan=loan).select_related("created_by")[:10]
        history = [{"at": m.created_at, "channel": "sms", "template": m.template_key, "state": m.state, "by": m.sent_by.name if m.sent_by else "",
                    "team": "marketing" if m.sent_by and m.sent_by.is_marketing else "collections"} for m in sms]
        history += [{"at": m.created_at, "channel": "whatsapp", "template": m.template_key, "state": m.state, "by": m.sent_by.name if m.sent_by else "",
                     "team": "marketing" if m.sent_by and m.sent_by.is_marketing else "collections"} for m in wa]
        history.sort(key=lambda r: r["at"], reverse=True)
        return Response({"customer": CustomerSerializer(loan).data, "calls": [call_row(c) for c in calls], "messages": history[:30],
                         "payment_links": [{"id": x.pk, "amount": str(x.amount), "state": x.state, "created_at": x.created_at, "paid_at": x.paid_at,
                                            "by": x.created_by.name if x.created_by else ""} for x in links]})


class CustomersExportView(HeadView):
    """The overdue list as a CSV with masked numbers. Every download is logged."""

    throttle_scope = "export"

    def get(self, request):
        qs = customers_qs(request.query_params)
        audit(request, "mkt_list_downloaded", user=request.user, detail=f"{qs.count()} rows")
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = 'attachment; filename="marketing-overdue-customers.csv"'
        w = csv.writer(resp)
        w.writerow(["Account", "Customer", "Mobile (masked)", "Product", "DPD", "Overdue", "Outstanding", "Last Marketing outcome", "Marketing calls"])
        for l in qs[:20000]:
            w.writerow([safe_cell(x) for x in [l.account_id, l.borrower_name, l.masked_mobile, l.product_code, l.dpd, l.overdue_amount, l.outstanding,
                                               dict(Outcome.choices).get(l.last_outcome, ""), l.calls_total]])
        return resp


# ------------------------------------------------------------------------------------------------ payment links in bulk
BULK_MAX = 200


class BulkSerializer(serializers.Serializer):
    channel = serializers.ChoiceField(choices=["sms", "whatsapp"])
    loan_ids = serializers.ListField(child=serializers.IntegerField(), min_length=1, max_length=BULK_MAX)
    template = serializers.CharField(max_length=40, required=False, allow_blank=True, default="")


class BulkSendView(HeadView):
    """Send the SMS or WhatsApp payment link to up to 200 customers at once. Each customer goes through the same checks as a single send (calling
    hours, paid or in dispute, valid number, WhatsApp opt-in and approved template, the daily limit per customer), so a refused one is reported, not forced."""

    throttle_scope = "bulk"

    def post(self, request):
        ser = BulkSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        send = send_sms_for_loan if d["channel"] == "sms" else send_whatsapp_for_loan
        sent, refused, failed = 0, [], 0
        for loan in Loan.objects.filter(pk__in=d["loan_ids"]):
            try:
                m = send(loan, request.user, template_key=d["template"] or None)
            except SendRefused as exc:
                refused.append({"loan": loan.pk, "account_id": loan.account_id, "reason": str(exc)})
                continue
            if m.state == "sent":
                sent += 1
            else:
                failed += 1
        audit(request, "mkt_bulk_sent", user=request.user, detail=f"{d['channel']}: {sent} sent, {len(refused)} refused, {failed} failed")
        return Response({"sent": sent, "refused": refused[:50], "refused_count": len(refused), "failed": failed})


# ------------------------------------------------------------------------------------------------ the campaign
class CampaignSerializer(serializers.Serializer):
    active = serializers.BooleanField(required=False)
    caller_id = serializers.RegexField(r"^\d{0,20}$", required=False, allow_blank=True, error_messages={"invalid": "Digits only."})
    rules = serializers.DictField(required=False)


def _campaign_payload(camp):
    return {"label": camp.label, "running": bool(camp.active), "configured": camp.configured, "caller_id": camp.caller_id,
            "smartflo_campaign_id": camp.smartflo_campaign_id, "smartflo_list_id": camp.smartflo_list_id,
            "rules": {**RULE_DEFAULTS, **(camp.rules or {})}, "waiting": services.pool(camp).count(),
            "last_pushed_at": camp.last_pushed_at, "last_pushed_count": camp.last_pushed_count, "enabled": dv.enabled(),
            "max_attempts_per_day": services.MAX_ATTEMPTS_PER_DAY, "window": "08:00-19:00"}


class CampaignView(HeadView):
    def get(self, request):
        return Response(_campaign_payload(services.campaign()))

    def put(self, request):
        ser = CampaignSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        camp = services.campaign()
        changes = []
        if "rules" in d:
            rules, err = clean_rules(d["rules"])
            if err:
                return dv.bad(err)
            camp.rules = rules
            changes.append("rules")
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
        return Response(_campaign_payload(camp))


class CampaignRefreshView(HeadView):
    """Put today's customers who are not in the Smartflo list yet into it."""

    throttle_scope = "dial"

    def post(self, request):
        camp = services.campaign()
        if not dv.enabled():
            return dv.bad("The dialler is switched off on this server.")
        if not camp.configured:
            return dv.bad("The campaign is not connected to Smartflo yet. Ask the Admin to create it first.")
        sent, total, error = services.push_pool(camp, dv.get_client(), by=request.user)
        audit(request, "mkt_list_refreshed", user=request.user, object_type="campaign", object_id=camp.pk, detail=f"{sent} of {total}" + (" (stopped on an error)" if error else ""))
        return Response({"sent": sent, "total": total, "error": error, "campaign": _campaign_payload(camp)})


class CampaignRoutingView(HeadView):
    """What happens next: the next five customers and which free agents would get them, longest idle first. Nothing is dialled."""

    def get(self, request):
        board = services.live_board()
        free = [r for r in board if r["state"] == "available"]
        camp = services.campaign()
        nxt = list(services.pool(camp).order_by("-dpd", "account_id")[:5])
        rows = []
        for i, loan in enumerate(nxt):
            rows.append({"account_id": loan.account_id, "borrower_name": loan.borrower_name, "dpd": loan.dpd,
                         "goes_to": free[i % len(free)]["name"] if free else ""})
        return Response({"free_agents": [r["name"] for r in free], "next": rows})
