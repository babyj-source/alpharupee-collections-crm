from django.conf import settings
from django.db import models


class Campaign(models.Model):
    """One dialler campaign. The six built-in ones (custom=False) have fixed rules in pools.py; the head can add custom ones
    with rules of their own. The Smartflo campaign and list ids are typed in by the head or Admin."""

    key = models.CharField(max_length=40, unique=True)  # built-in: dpd0, dpd1_7, dpd8_15, dpd16, ptp, callback; custom: c_<name>
    custom = models.BooleanField(default=False)
    rules = models.JSONField(default=dict, blank=True, help_text="custom campaigns only: who is eligible")
    label = models.CharField(max_length=60)
    sort = models.PositiveSmallIntegerField(default=0)
    smartflo_campaign_id = models.CharField(max_length=20, blank=True)
    smartflo_list_id = models.CharField(max_length=20, blank=True, help_text="Smartflo lead list the CRM pushes customers into")
    active = models.BooleanField(default=False, help_text="agents can only start a session on an active campaign")
    team = models.CharField(max_length=12, default="collections", db_index=True,
                            help_text="collections or marketing. A Marketing campaign is run from the Marketing screens, never from the Collections ones")
    caller_id = models.CharField(max_length=20, blank=True, help_text="the number the customer sees for this campaign (digits). Empty = the server's SMARTFLO_CALLER_ID")
    account = models.CharField(max_length=10, default="main", help_text="the Smartflo account this campaign dials from (main = the 1600 account, alt = the second account). The Head can switch it")
    per_agent = models.BooleanField(default=False, help_text="each agent gets a Smartflo campaign and lead list of their own (made on their first start), so agents never ring each other's customers")
    last_pushed_at = models.DateTimeField(null=True, blank=True)
    last_pushed_count = models.IntegerField(default=0)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort", "id"]

    @property
    def configured(self):
        return bool(self.smartflo_campaign_id and self.smartflo_list_id)

    @property
    def startable(self):
        """Agents may start it once it is switched on and either has its own Smartflo ids or makes them per agent."""
        return bool(self.active and (self.per_agent or self.configured))


class AgentRoute(models.Model):
    """The Smartflo campaign and lead list made for one agent in one campaign (Campaign.per_agent). Only that agent is attached to the
    Smartflo campaign and only that agent's customers are in the list, so Smartflo rings nobody else's customers for them."""

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="routes")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    smartflo_campaign_id = models.CharField(max_length=20)
    smartflo_list_id = models.CharField(max_length=20)
    smartflo_name = models.CharField(max_length=80, help_text="the campaign's name in Smartflo")
    account = models.CharField(max_length=10, default="main", help_text="the Smartflo account the campaign and list were made in")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["campaign", "user", "account"], name="uniq_agent_route_account")]


class CampaignSlot(models.Model):
    """The Smartflo campaign and lead-list ids a CRM campaign has in an account it is NOT on right now. When the Head switches the campaign
    to another account, the ids it had there come back from here, so switching back does not make a second copy in Smartflo."""

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="slots")
    account = models.CharField(max_length=10)
    smartflo_campaign_id = models.CharField(max_length=20, blank=True)
    smartflo_list_id = models.CharField(max_length=20, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["campaign", "account"], name="uniq_campaign_slot")]


class AccountLogin(models.Model):
    """How a CRM agent is known in the SECOND Smartflo account (its own login id and agent number). The first account's are on DialerProfile."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="account_logins")
    account = models.CharField(max_length=10)
    login_id = models.CharField(max_length=120, blank=True)
    agent_number = models.CharField(max_length=20, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "account"], name="uniq_account_login")]


class DispositionMap(models.Model):
    """CRM call outcome -> Smartflo disposition status id (needed to release the agent for the next call)."""

    crm_code = models.CharField(max_length=30)
    account = models.CharField(max_length=10, default="main", help_text="each Smartflo account has its own outcome list and ids")
    smartflo_status_id = models.CharField(max_length=20, blank=True)
    smartflo_code = models.CharField(max_length=10, blank=True, help_text="the outcome's short code in Smartflo (5 letters at most)")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["account", "crm_code"], name="uniq_disposition_account")]


class DialerProfile(models.Model):
    """How a CRM agent appears in Smartflo. The Smartflo password is never stored."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="dialer_profile")
    smartflo_email = models.EmailField(blank=True)
    agent_number = models.CharField(max_length=20, blank=True, help_text="the agent's Smartflo number, used for click-to-call")


class DialerSession(models.Model):
    """An agent's logged-in dialler session. Holds the agent's 1-hour Smartflo token, encrypted."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    campaign = models.ForeignKey(Campaign, on_delete=models.PROTECT, related_name="+")
    token_enc = models.TextField()
    token_expires_at = models.DateTimeField()
    started_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    last_unique_id = models.CharField(max_length=80, blank=True)
    last_loan = models.ForeignKey("loans.Loan", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    released = models.BooleanField(default=True, help_text="Smartflo has been told the outcome of the last call")
    last_seen_at = models.DateTimeField(null=True, blank=True, help_text="last time the agent's Dialer screen checked in")
    on_call = models.BooleanField(default=False, help_text="as of last_seen_at")
    paused_at = models.DateTimeField(null=True, blank=True, help_text="the agent paused the campaign (no new customers are dialled) and has not resumed")
    pause_reason = models.CharField(max_length=20, blank=True, help_text="key of the reason chosen (see PAUSE_REASONS)")

    class Meta:
        indexes = [models.Index(fields=["user", "ended_at"])]


# Why an agent may pause the campaign. The key is stored; the label is what people read.
PAUSE_REASONS = [
    ("lunch", "Lunch break"),
    ("tea", "Tea or short break"),
    ("meeting", "Team meeting or training"),
    ("tech", "Technical problem (phone, headset, internet)"),
    ("paperwork", "Customer follow-up or paperwork"),
    ("personal", "Personal or health"),
    ("other", "Other"),
]
PAUSE_LABELS = dict(PAUSE_REASONS)


class DialerPause(models.Model):
    """Each pause of a campaign by an agent, with the reason, so a head can see where the time went."""

    session = models.ForeignKey(DialerSession, on_delete=models.CASCADE, related_name="pauses")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    reason = models.CharField(max_length=20)
    started_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["user", "started_at"])]


class CampaignPush(models.Model):
    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="pushes")
    by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    leads = models.IntegerField(default=0)
    ok = models.BooleanField(default=False)
    error = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class PushedLead(models.Model):
    """A customer sent to a campaign's Smartflo list on a given day, so starting again does not send them twice."""

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="+")
    loan = models.ForeignKey("loans.Loan", on_delete=models.CASCADE, related_name="+")
    pushed_on = models.DateField()
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    withdrawn = models.BooleanField(default=False, help_text="taken out of the Smartflo list again (the agent left the campaign) and not yet sent back")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["campaign", "loan", "pushed_on"], name="uniq_pushed_lead")]
        indexes = [models.Index(fields=["pushed_on", "campaign"])]


class SmartfloSetting(models.Model):
    """Ids the CRM created or found in Smartflo during set-up (for example the call-outcomes list)."""

    key = models.CharField(max_length=40, unique=True)
    value = models.CharField(max_length=120, blank=True)


class CallStat(models.Model):
    """One outbound call the dialler placed, read from Smartflo's call records by `manage.py pull_calls`, kept without the customer's number. The MIS
    adds these up per caller ID (the number the customer saw) to show which numbers customers pick up."""

    call_id = models.CharField(max_length=64, unique=True)
    account = models.CharField(max_length=10, default="main", help_text="the Smartflo account the call was placed from")
    caller_id = models.CharField(max_length=20, db_index=True, help_text="the number the customer saw (last 10 digits)")
    team = models.CharField(max_length=12, default="collections")
    campaign_name = models.CharField(max_length=80, blank=True)
    at = models.DateTimeField(db_index=True)
    status = models.CharField(max_length=20, blank=True)
    customer_picked = models.BooleanField(default=False, help_text="the customer answered (an agent may or may not have been free to take the call)")
    agent_answered = models.BooleanField(default=False, help_text="an agent took the call")
    talk_seconds = models.PositiveIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["caller_id", "at"])]


class DialAttempt(models.Model):
    """One call Smartflo made for an agent's session, as the CRM saw it while the Dialer screen was open. Holds no phone numbers."""

    session = models.ForeignKey(DialerSession, on_delete=models.CASCADE, related_name="attempts")
    loan = models.ForeignKey("loans.Loan", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    call_id = models.CharField(max_length=80)
    state = models.CharField(max_length=12, default="ringing")  # ringing, connected, ended
    started_at = models.DateTimeField()
    connected_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    outcome_sent = models.BooleanField(default=False, help_text="Smartflo has been told the outcome of this call")

    class Meta:
        ordering = ["-started_at", "-id"]
        constraints = [models.UniqueConstraint(fields=["session", "call_id"], name="uniq_attempt_call")]
