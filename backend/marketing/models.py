"""The Marketing team's own records. Collections data (a loan's CRM status, timeline, promises, call-backs) is never written by Marketing:
what Marketing does is kept here, keyed by loan, so the two teams cannot disturb each other's numbers."""
from django.conf import settings
from django.db import models


class Outcome(models.TextChoices):
    """What the agent saves after an answered call. The Marketing outcome list is short on purpose (open question in the scope document)."""

    PROMISE = "promise", "Promise to pay"
    PAID = "paid_today", "Paid / paying now"
    LINK = "link_requested", "Asked for the payment link"
    CALL_BACK = "call_back", "Call back later"
    REFUSES = "refuses", "Refuses to pay"
    DISPUTE = "dispute", "Dispute / complaint"
    WRONG_NUMBER = "wrong_number", "Wrong number"
    NOT_INTERESTED = "not_interested", "Not interested"
    NO_ANSWER = "no_answer", "No answer"


# Outcomes where the customer was actually spoken to.
SPOKEN = {"promise", "paid_today", "link_requested", "call_back", "refuses", "dispute", "not_interested"}


class MarketingCall(models.Model):
    """One Marketing call and what the agent made of it. Holds no phone numbers."""

    agent = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    loan = models.ForeignKey("loans.Loan", on_delete=models.CASCADE, related_name="marketing_calls")
    attempt = models.OneToOneField("dialer.DialAttempt", null=True, blank=True, on_delete=models.SET_NULL, related_name="marketing_call")
    outcome = models.CharField(max_length=20, choices=Outcome.choices)
    note = models.CharField(max_length=300, blank=True)
    promise_date = models.DateField(null=True, blank=True)
    promise_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    called_at = models.DateTimeField(help_text="when the call started")
    talk_seconds = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-called_at", "-id"]
        indexes = [models.Index(fields=["agent", "-called_at"]), models.Index(fields=["loan", "-called_at"]), models.Index(fields=["-called_at"])]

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
    recovered = models.DecimalField(max_digits=14, decimal_places=2, default=8000)
    updated_at = models.DateTimeField(auto_now=True)


class LosLead(models.Model):
    """A customer who started a loan application in the LOS and stopped. Copied from the LOS (read-only MongoDB) by `manage.py sync_los`.
    Holds only what a Marketing agent needs to call: application id, name, mobile, where the customer stopped and when they were last active.
    Never holds PAN, Aadhaar, date of birth, address, bank details or documents."""

    class Campaign(models.TextChoices):
        APPROVED = "approved", "Approved, not completing"
        APPLICATION = "application", "Push to Deal"

    application_id = models.CharField(max_length=40, unique=True)
    campaign = models.CharField(max_length=12, choices=Campaign.choices)
    reason = models.CharField(max_length=20, help_text="the step the customer stopped at (see marketing.los.REASONS)")
    name = models.CharField(max_length=120, blank=True)
    mobile = models.CharField(max_length=15)
    stage = models.CharField(max_length=30)
    status = models.CharField(max_length=30)
    last_activity = models.DateTimeField(help_text="the LOS's last update on the application")
    in_pool = models.BooleanField(default=True, help_text="false once the customer moved on, went quiet for too long or turned out to hold an active loan")
    first_seen = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["campaign", "in_pool", "-last_activity"]), models.Index(fields=["mobile"])]
