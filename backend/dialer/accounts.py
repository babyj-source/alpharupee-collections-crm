"""The Smartflo accounts the CRM can dial from.

"main" is the account the CRM has always used (the 1600 number): SMARTFLO_API_TOKEN, SMARTFLO_CALLER_ID. "alt" is a second, separate Smartflo
account (the 8065 number) with its own API token, its own agents (their own login ids and agent numbers), its own lead lists, campaigns and
call-outcome list. Both tokens live only in the server's settings file (deploy/server/set-smartflo.sh), never in the database or the browser.

A Collections campaign runs on one account at a time (Campaign.account); the Head can move it from one to the other."""
from types import SimpleNamespace

from django.conf import settings

MAIN = "main"
ALT = "alt"
KEYS = (MAIN, ALT)


def clean(key):
    return key if key in KEYS else MAIN


def token(key=MAIN):
    return (settings.SMARTFLO_ALT_API_TOKEN if clean(key) == ALT else settings.SMARTFLO_API_TOKEN) or ""


def caller_id(key=MAIN):
    """The account's default outgoing number (digits as typed)."""
    return (settings.SMARTFLO_ALT_CALLER_ID if clean(key) == ALT else settings.SMARTFLO_CALLER_ID) or ""


def did_id(key=MAIN):
    return (settings.SMARTFLO_ALT_CALLER_DID_ID if clean(key) == ALT else settings.SMARTFLO_CALLER_DID_ID) or ""


def label(key=MAIN):
    """What people see: the account's own label, else its default number, else a plain name."""
    own = settings.SMARTFLO_ALT_LABEL if clean(key) == ALT else settings.SMARTFLO_MAIN_LABEL
    if own:
        return own
    digits = "".join(c for c in caller_id(key) if c.isdigit())
    if digits:
        return f"{digits[-10:]} account"
    return "Second account" if clean(key) == ALT else "Main account"


def configured(key=MAIN):
    return bool(token(key))


def available():
    """The accounts that have a token, main first. The second one only appears once its token is set on the server."""
    return [k for k in KEYS if k == MAIN or configured(k)]


def describe():
    return [{"key": k, "label": label(k), "caller_id": caller_id(k), "configured": configured(k)} for k in KEYS if k == MAIN or configured(k)]


def token_of(client):
    """The token of the account a client talks to (a test double without one falls back to the main token)."""
    return getattr(client, "token", None) or token(MAIN)


def profile_for(user, key=MAIN):
    """How this CRM user is known in that Smartflo account: an object with `smartflo_email` (the login id) and `agent_number`, or None."""
    from .models import AccountLogin, DialerProfile

    if clean(key) == MAIN:
        return DialerProfile.objects.filter(user=user).first()
    row = AccountLogin.objects.filter(user=user, account=clean(key)).first()
    return SimpleNamespace(smartflo_email=row.login_id, agent_number=row.agent_number) if row else None


def not_ready_text(key=MAIN):
    if clean(key) == MAIN:
        return "Your Smartflo login id is not set up yet. Ask the Admin to add it under Campaigns, Setup."
    return (f"Your Smartflo login id for the {label(key)} is not set up yet. Ask the Admin to add it under Campaigns, Setup "
            f"(the second login id).")


def campaign_caller_id(camp):
    """The caller ID (last 10 digits) a campaign dials from as the CRM has it configured: the campaign's own number if the Head chose one, else the
    default number of its Smartflo account."""
    own = "".join(c for c in str(camp.caller_id or "") if c.isdigit())
    return (own or "".join(c for c in caller_id(camp.account) if c.isdigit()))[-10:]
