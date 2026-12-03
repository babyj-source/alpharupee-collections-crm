from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers

from accounts.models import mask_mobile

from .los import EVENTS, REASONS, SEGMENTS, repayment
from .models import MarketingCall, Outcome


def lead_data(lead):
    """What Marketing sees of a lead: who, a masked number, where the customer stopped and when they were last active in the LOS."""
    return {"id": lead.pk, "application_id": lead.application_id, "name": lead.name, "mobile": mask_mobile(lead.mobile), "campaign": lead.campaign,
            "reason": lead.reason, "reason_label": REASONS.get(lead.reason, lead.reason), "last_activity": lead.last_activity, "in_pool": lead.in_pool}


GROUP = "Telesales"


def _screen_mobile(mobile):
    """99••••9890: first two and last four digits, as on the agent's screen in the Push to Deal prototype."""
    d = "".join(ch for ch in (mobile or "") if ch.isdigit())[-10:]
    return f"{d[:2]}••••{d[-4:]}" if len(d) == 10 else mask_mobile(mobile)


def screen_pop(lead, user, agent_number=""):
    """Everything the agent sees once a call is connected: segment, tier, application, customer, offer, last step and who is calling.
    The mobile number is masked; the figures come from the LOS copy made by sync_los."""
    seg = SEGMENTS.get(lead.reason)
    amount = float(lead.offer_amount) if lead.offer_amount is not None else None
    rate = float(lead.roi_rate) if lead.roi_rate is not None else None
    due = repayment(lead.offer_amount, lead.roi_rate, lead.roi_unit, lead.tenure_days)
    return {
        "segment": {"code": seg[0], "name": seg[1]} if seg else {"code": "", "name": REASONS.get(lead.reason, lead.reason)},
        "tier": seg[2] if seg else "",
        "mobile_screen": _screen_mobile(lead.mobile),
        "offer": {"amount": amount, "product": lead.offer_product, "roi_rate": rate, "roi_unit": lead.roi_unit, "tenure_days": lead.tenure_days,
                  "repayment": float(due) if due is not None else None, "expiry": None},
        "last_event": EVENTS.get(lead.reason, ""),
        "abandoned_at": lead.last_activity,
        "group": GROUP,
        "agent": {"number": agent_number, "name": getattr(user, "name", "") or ""},
    }


def call_row(c):
    lead = c.lead
    return {"id": c.pk, "at": c.called_at, "agent": c.agent.name, "outcome": c.outcome, "outcome_label": c.get_outcome_display(), "note": c.note,
            "callback_at": c.callback_at, "talk_seconds": c.talk_seconds, "application_id": lead.application_id if lead else "",
            "customer_name": lead.name if lead else "", "reason_label": REASONS.get(lead.reason, lead.reason) if lead else "", "lead": c.lead_id}


class OutcomeSerializer(serializers.Serializer):
    lead = serializers.IntegerField()
    outcome = serializers.ChoiceField(choices=[v for v, _ in Outcome.choices if v != "no_answer"])
    note = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    callback_at = serializers.DateTimeField(required=False, allow_null=True)

    def validate(self, d):
        if d["outcome"] == "call_back":
            when = d.get("callback_at")
            if not when:
                raise serializers.ValidationError("Pick the time the customer asked to be called back.")
            if when <= timezone.now():
                raise serializers.ValidationError("The call-back time must be in the future.")
            if timezone.localtime(when).date() > timezone.localdate() + timedelta(days=7):
                raise serializers.ValidationError("The call-back time must be within the next 7 days.")
        if d["outcome"] == "needs_help" and not d.get("note", "").strip():
            raise serializers.ValidationError("Say in the note what help the customer needs.")
        return d
