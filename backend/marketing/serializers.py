from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers

from accounts.models import mask_mobile

from .los import REASONS
from .models import MarketingCall, Outcome


def lead_data(lead):
    """What Marketing sees of a lead: who, a masked number, where the customer stopped and when they were last active in the LOS."""
    return {"id": lead.pk, "application_id": lead.application_id, "name": lead.name, "mobile": mask_mobile(lead.mobile), "campaign": lead.campaign,
            "reason": lead.reason, "reason_label": REASONS.get(lead.reason, lead.reason), "last_activity": lead.last_activity, "in_pool": lead.in_pool}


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
