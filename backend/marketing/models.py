"""The Marketing team's own records. Marketing calls customers who started a loan application in the LOS and stopped (see los.py); what
Marketing does is kept here, keyed by LOS lead, so Collections' records (a loan's status, timeline, promises, call-backs) are never touched."""
from django.conf import settings
from django.db import models
from django.utils import timezone


class Outcome(models.TextChoices):
    """What the agent saves after an answered call. "No answer" is saved by the CRM itself when nobody picked up."""

    WILL_COMPLETE = "will_complete", "Will complete today"
    CALL_BACK = "call_back", "Call back later"
    NEEDS_HELP = "needs_help", "Needs help (see note)"
    NOT_INTERESTED = "not_interested", "Not interested"
    WRONG_NUMBER = "wrong_number", "Wrong number"
    TOOK_LOAN = "took_loan", "Took a loan elsewhere"
    NO_ANSWER = "no_answer", "No answer"


# Outcomes where the customer was actually spoken to.
SPOKEN = {"will_complete", "call_back", "needs_help", "not_interested", "took_loan"}
# After these the customer is not rung again for LOS_RECENT_DAYS (the customer said no, or the number is not theirs).
CLOSED = {"not_interested", "wrong_number", "took_loan"}


class MarketingCall(models.Model):
    """One Marketing call and what the agent made of it. Holds no phone numbers."""

    agent = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    lead = models.ForeignKey("marketing.LosLead", null=True, blank=True, on_delete=models.CASCADE, related_name="calls")
    attempt = models.OneToOneField("dialer.DialAttempt", null=True, blank=True, on_delete=models.SET_NULL, related_name="marketing_call")
    outcome = models.CharField(max_length=20, choices=Outcome.choices)
    note = models.CharField(max_length=300, blank=True)
    callback_at = models.DateTimeField(null=True, blank=True, help_text="'Call back later': when the customer asked to be rung")
    called_at = models.DateTimeField(help_text="when the call started")
    talk_seconds = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-called_at", "-id"]
        indexes = [models.Index(fields=["agent", "-called_at"]), models.Index(fields=["lead", "-called_at"]), models.Index(fields=["-called_at"])]

    @property
    def spoken(self):
        return self.outcome in SPOKEN


class AgentStatus(models.Model):
    """How long each Marketing agent was available, on a break or offline: one row per stretch, so the head sees where the time went."""

    class State(models.TextChoices):
        AVAILABLE = "available", "Available"
        BREAK = "break", "On a break"

    agent = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    state = models.CharField(max_length=10, choices=State.choices)
    reason = models.CharField(max_length=20, blank=True)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["agent", "-started_at"])]


class TargetSetting(models.Model):
    """Daily targets the Marketing Head sets for each agent (changes are written to the audit log)."""

    agent = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    dials = models.PositiveIntegerField(default=40)
    talks = models.PositiveIntegerField(default=15, help_text="customers actually spoken to")
    updated_at = models.DateTimeField(auto_now=True)


class LosLead(models.Model):
    """A customer who started a loan application in the LOS and stopped. Copied from the LOS (read-only MongoDB) by `manage.py sync_los`.
    Holds only what a Marketing agent needs to call: application id, name, mobile, where the customer stopped, when they were last active and the offer terms.
    Never holds PAN, Aadhaar, date of birth, address, bank details or documents."""

    class Campaign(models.TextChoices):
        APPROVED = "approved", "Approved, not completing"
        APPLICATION = "application", "Push to Deal"
        MISSED = "missed", "Missed callback (sales)"
        REPEAT = "repeat", "Repeat (closed loan)"
        CALLBACK = "callback", "Call back"           # customers an agent promised to ring: their LosLead stays in the campaign it came from

    application_id = models.CharField(max_length=40, unique=True, help_text="the LOS application id; for a missed call or a closed loan, the CRM's own case id (MC... / RP...)")
    campaign = models.CharField(max_length=12, choices=Campaign.choices)
    reason = models.CharField(max_length=20, help_text="the step the customer stopped at (see marketing.los.REASONS)")
    name = models.CharField(max_length=120, blank=True)
    mobile = models.CharField(max_length=15)
    stage = models.CharField(max_length=30)
    status = models.CharField(max_length=30)
    last_activity = models.DateTimeField(help_text="the LOS's last update on the application")
    offer_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, help_text="the amount offered (LOS data.alrpLoanDetails), when the application has an offer")
    offer_product = models.CharField(max_length=10, blank=True, help_text="the LOS product id of the offer, for example P2")
    roi_rate = models.DecimalField(max_digits=8, decimal_places=3, null=True, blank=True, help_text="interest rate of the offer, in per cent per roi_unit")
    roi_unit = models.CharField(max_length=6, blank=True, help_text="day or year")
    tenure_days = models.PositiveIntegerField(null=True, blank=True, help_text="repayment period of the offer in days")
    in_pool = models.BooleanField(default=True, help_text="false once the customer moved on, went quiet for too long or turned out to hold an active loan")
    first_seen = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["campaign", "in_pool", "-last_activity"]), models.Index(fields=["mobile"])]


class AgentCampaign(models.Model):
    """Which of the two campaigns a Marketing agent works on. The Marketing Head sets it and can move the agent at any time. An agent is in
    one campaign (one Smartflo campaign) at a time."""

    agent = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    campaign = models.CharField(max_length=12, choices=LosLead.Campaign.choices)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)


class LeadAttempt(models.Model):
    """Which LOS lead a Smartflo call (a dialler attempt) was to. Marketing's own link, so the dialler's tables stay about loans."""

    attempt = models.OneToOneField("dialer.DialAttempt", on_delete=models.CASCADE, related_name="lead_link")
    lead = models.ForeignKey(LosLead, on_delete=models.CASCADE, related_name="attempts")


class LeadPush(models.Model):
    """A lead sent to a Marketing campaign's Smartflo list, so it is not sent twice in a day (a lead whose customer asked for a call-back
    later today is sent again once that time has come)."""

    campaign = models.ForeignKey("dialer.Campaign", on_delete=models.CASCADE, related_name="+")
    lead = models.ForeignKey(LosLead, on_delete=models.CASCADE, related_name="pushes")
    pushed_on = models.DateField()
    pushed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["pushed_on", "campaign"])]


class UnansweredCall(models.Model):
    """A call the Marketing dialler placed that nobody picked up (missed, or dropped because no agent was free), read from Smartflo's call
    records by `manage.py pull_calls`. The CRM only sees a call on an agent's screen once it is answered, so without these every dial looked
    answered (Dials always equalled Connected). Answered calls are not stored here: the agents' own screens already record them."""

    call_id = models.CharField(max_length=64, unique=True)
    campaign = models.CharField(max_length=12, choices=LosLead.Campaign.choices)
    agent = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", help_text="the agent whose phone was rung, when Smartflo says")
    lead = models.ForeignKey(LosLead, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    number_last4 = models.CharField(max_length=4, blank=True)
    status = models.CharField(max_length=20)
    customer_answered = models.BooleanField(default=False, help_text="the customer picked up but no agent took the call (dropped, or hung up while waiting): a Missed callback case")
    at = models.DateTimeField(db_index=True)
