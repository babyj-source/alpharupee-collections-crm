"""Create the Smartflo side of a campaign from the CRM: the lead list, the call-outcome list, and the dialler campaign.

Built from Smartflo's public API reference. That reference documents what to SEND but not what comes back for the create calls
(only success and message), so after every create the CRM reads the lists back and finds the new item by its name. Anything it
cannot find is reported, and the Admin can type the id in by hand as before. Re-running is safe: an item that already exists in
Smartflo under the same name is adopted, not created twice."""
import re

from accounts.models import Role, User
from loans.workflow import DISPOSITIONS

from django.conf import settings

from . import accounts
from .models import AccountLogin, Campaign, DialerProfile, DispositionMap, SmartfloSetting
from .smartflo import SmartfloError, find_id, walk_dicts

LEAD_FIELDS = ["Phone Number", "Name", "Account ID"]   # field_0, field_1, field_2 as pushed by pools.lead_pairs
OUTCOME_LIST = "CRM call outcomes"
# Smartflo does not take symbols in names, so the outcomes are made there with plain words (letters and spaces) and a short code of
# letters only. The CRM keeps its own labels; the pairing is by the Smartflo id saved against each CRM outcome.
SMARTFLO_OUTCOME_NAMES = {
    "ptp_given": "Connected PTP given",
    "paid_today": "Connected paid today",
    "will_pay_no_date": "Connected will pay no date",
    "refuses": "Connected refuses to pay",
    "dispute": "Connected dispute or complaint",
    "needs_senior": "Connected needs senior agent",
    "reference_contacted": "Reference contacted",
    "wrong_number": "Wrong number",
    "not_reachable": "Not reachable or switched off",
    "no_answer": "No answer",
    "call_back_later": "Call back later",
}


# Smartflo allows at most 5 characters in a code, letters only.
SMARTFLO_OUTCOME_CODES = {
    "ptp_given": "ptp", "paid_today": "paid", "will_pay_no_date": "willp", "refuses": "refus", "dispute": "dispt",
    "needs_senior": "senr", "reference_contacted": "refct", "wrong_number": "wrong", "not_reachable": "unrch",
    "no_answer": "noans", "call_back_later": "cback",
}


def smartflo_outcome(code):
    """(name, code) to create in Smartflo for a CRM outcome: plain words, and a short letters-only code (5 characters at most)."""
    return SMARTFLO_OUTCOME_NAMES[code], SMARTFLO_OUTCOME_CODES[code]

# Settings the CRM chooses for a new campaign. They follow the example Smartflo's dialler team tested ("calls are connecting"):
# ratio dialling 1:1, Dial Out (Session) so each agent has one session call for the shift, agent extension (softphone), callbacks only
# to the same agent. The business rules are ours: up to 3 attempts, 30 minutes apart, a 60-second wrap-up after each call, and the
# not-reached and busy customers are dialled again. Review them in Smartflo after the first campaign is made.
CAMPAIGN_DEFAULTS = {
    "dial_method": "2", "dial_ratio": "1",
    "dial_in_type": "3",
    "connect_agent_through": "2",
    "list_traversal_order": "1",                        # oldest lead first; the CRM pushes the highest days-past-due first
    "number_of_retry": "3", "retry_after_minutes": "30",
    "auto_disposition_cancel_duration": "60", "ring_timeout": "30", "queue_timeout": "10", "ring_strategy": "1",
    "dial_status": ["0", "-1", "-5", "-8", "-9"],       # Smartflo's codes: new, undisposed (dialled, no outcome), call drop, missed by agent, queue missed
    "hide_lead_details": True, "update_lead_details": True, "agent_only_callback": True, "enable_web_form": 0,
}


SMARTFLO_NAME_MAX = 25      # Smartflo refuses a lead list name (and a campaign name) longer than this


def clean_name(text, prefix="", limit=60):
    """A name Smartflo accepts: letters, digits and single spaces only (no dashes, dots, slashes or other symbols)."""
    t = re.sub(r"[^A-Za-z0-9]+", " ", f"{prefix} {text}").strip()
    return t[:limit].strip()


RULE_KEYS = ("number_of_retry", "retry_after_minutes", "dial_status")


def apply_dial_rules_everywhere(camp, client):
    """apply_dial_rules for a campaign's own Smartflo campaign and for every agent's campaign made for it. Returns how many were updated."""
    done = 0
    if camp.smartflo_campaign_id:
        apply_dial_rules(camp, client)
        done += 1
    for route in camp.routes.filter(account=camp.account):
        client.update_campaign(route.smartflo_campaign_id, {k: CAMPAIGN_DEFAULTS[k] for k in RULE_KEYS})
        done += 1
    if not done:
        raise SetupError("This campaign is not connected to Smartflo yet.")
    return done


def apply_caller_id(camp, client):
    """Tell Smartflo which outgoing number the campaign (and every agent's own campaign made for it) dials from: the campaign's own number if the
    Head chose one, else the account's default. Returns how many Smartflo campaigns were updated; raises SetupError if the number is not on the
    account or nothing is connected yet (then the number is simply used when the campaign is made)."""
    did = caller_did_id(client, camp.caller_id, camp.account)
    ids = ([camp.smartflo_campaign_id] if camp.smartflo_campaign_id else []) + [r.smartflo_campaign_id for r in camp.routes.filter(account=camp.account)]
    for cid in ids:
        client.update_campaign(cid, {"outbound_caller_id": [str(did)]})
    return len(ids)


def apply_dial_rules(camp, client):
    """Push the CRM's retry rules (how many times, how long between, which lead statuses are dialled) to a campaign already made in
    Smartflo. Campaigns made before the dial_status codes were corrected only dialled brand-new leads, so a customer Smartflo had
    already tried once (status Undisposed) was never rung again."""
    if not camp.smartflo_campaign_id:
        raise SetupError("This campaign is not connected to Smartflo yet.")
    body = {k: CAMPAIGN_DEFAULTS[k] for k in RULE_KEYS}
    client.update_campaign(camp.smartflo_campaign_id, body)
    return body


class SetupError(Exception):
    """A problem the Admin can fix; the message says how."""


def _get(key):
    row = SmartfloSetting.objects.filter(key=key).first()
    return row.value if row else ""


def _put(key, value):
    SmartfloSetting.objects.update_or_create(key=key, defaults={"value": str(value)})


def _list_key(account):
    return "disposition_list_id" if accounts.clean(account) == accounts.MAIN else f"disposition_list_id_{accounts.clean(account)}"


def outcome_list_id(account="main"):
    return _get(_list_key(account))


def _smartflo_users(client):
    return [d for d in walk_dicts(client.list_users()) if "login_id" in d]


def users_for_screen(client):
    """Smartflo users as {user_id, name, login_id, agent_number}, so the Admin can map CRM agents."""
    out = []
    for d in _smartflo_users(client):
        agent = d.get("agent") if isinstance(d.get("agent"), dict) else {}
        out.append({"user_id": d.get("id"), "name": str(d.get("name") or ""), "login_id": str(d.get("login_id") or ""),
                    "agent_number": str(agent.get("id") or "")})
    return out


def provision_outcomes(client, account="main"):
    """Make the 'CRM call outcomes' list in Smartflo, add the 11 outcomes, and save each outcome's Smartflo id. Every Smartflo account has
    its own list and its own ids, so this is run for each account the CRM dials from."""
    account = accounts.clean(account)
    steps = []
    listing = client.list_disposition_lists()
    list_id = find_id(listing, name=OUTCOME_LIST)
    if list_id:
        steps.append("The outcomes list already exists in Smartflo; using it.")
    else:
        client.create_disposition_list(OUTCOME_LIST, "Call outcomes used by the Collections CRM")
        list_id = find_id(client.list_disposition_lists(), name=OUTCOME_LIST)
        if not list_id:
            raise SetupError("Smartflo created the outcomes list but did not say which id it has. Open Smartflo, copy the list id, "
                             "and ask IT to store it, or enter each outcome id by hand in the table.")
        steps.append("Created the outcomes list in Smartflo.")
    _put(_list_key(account), list_id)

    existing = client.list_disposition_lists()
    added, missing = 0, []
    for code, (label, _g, _s) in DISPOSITIONS.items():
        name, plain = smartflo_outcome(code)
        DispositionMap.objects.update_or_create(crm_code=code, account=account, defaults={"smartflo_code": plain})   # the codes are kept in the CRM too
        if find_id(existing, name=name, code=plain) or find_id(existing, name=label, code=code):
            continue
        try:
            client.add_disposition_status(list_id, name, plain)
            added += 1
        except SmartfloError as exc:
            if "already" not in str(exc).lower():      # "name/code already taken": it was made by hand in Smartflo, which is fine
                raise
    after = client.list_disposition_lists() if added else existing
    # The list reply does not show each outcome's id, but Smartflo's guide has a call that does: read the outcomes of our list.
    found_via = ""
    try:
        reader = getattr(client, "list_disposition_statuses", None)
        if reader:
            statuses = reader(list_id)
            after = {"lists": after, "statuses": statuses}
            found_via = "Read the outcomes' ids from Smartflo's outcome list."
    except SmartfloError as exc:
        steps.append(f"Could not read the outcome ids from Smartflo ({str(exc)[:160]}).")
    except Exception:
        pass
    if found_via:
        steps.append(found_via)
    mapped = 0
    for code, (label, _g, _s) in DISPOSITIONS.items():
        name, plain = smartflo_outcome(code)
        sid = None
        for d in walk_dicts(after):    # an item that is one of OUR outcomes (by code or name), not the list itself
            if d.get("id") in (None, "") or str(d["id"]) == str(list_id):
                continue
            c, n = str(d.get("code", "")).lower(), str(d.get("name", "")).strip().lower()
            if c in (code, plain) or n in (name.lower(), label.lower()):
                sid = str(d["id"])
                break
        if sid and sid.isdigit():
            DispositionMap.objects.update_or_create(crm_code=code, account=account, defaults={"smartflo_status_id": sid})
            mapped += 1
        else:
            missing.append(name)
    steps.append(f"Added {added} outcome(s); saved Smartflo ids for {mapped} of {len(DISPOSITIONS)}.")
    if missing:
        keys = sorted({k for d in list(walk_dicts(after))[:6] for k in d})
        steps.append("Smartflo does not show the outcomes' ids in its list reply (it shows: " + ", ".join(keys) + "). Smartflo needs each outcome's NUMBER "
                     "when the CRM reports a call's outcome, so type the numbers in the table (Smartflo: Select an Action, open the outcome and "
                     "read the number in its address), or ask Smartflo for them.")
    return {"list_id": list_id, "steps": steps, "mapped": mapped, "missing": missing}


def caller_did_id(client, number="", account=None):
    """The id Smartflo uses for the outgoing number (campaigns take the id, not the number). A campaign with a caller ID of its own (`number`,
    Marketing's) looks that number up in the account's list. Otherwise SMARTFLO_CALLER_DID_ID wins if set, else the account's number list is
    searched for SMARTFLO_CALLER_ID."""
    account = accounts.clean(account or getattr(client, "account", accounts.MAIN))
    number = "".join(c for c in str(number or "") if c.isdigit())
    if not number and accounts.did_id(account):
        return str(accounts.did_id(account))
    if not number and not accounts.caller_id(account):
        raise SetupError("The outgoing number is not set on the server for this account (SMARTFLO_CALLER_ID, or SMARTFLO_ALT_CALLER_ID for the second account). "
                         "Ask IT to run set-smartflo.sh caller <number>, or choose a number for the campaign.")
    want = number or "".join(c for c in accounts.caller_id(account) if c.isdigit())
    items = [d for d in walk_dicts(client.list_my_numbers()) if d.get("id") not in (None, "") and ("did" in d or "alias" in d)]
    for d in items:
        for field in ("did", "alias", "name"):
            have = "".join(c for c in str(d.get(field) or "") if c.isdigit())
            if have and (have == want or have.endswith(want) or want.endswith(have) and len(have) >= 8):
                return str(d["id"])
    shown = ", ".join(f"{d.get('did') or d.get('alias') or d.get('name')} (id {d['id']})" for d in items[:8]) or "none returned"
    raise SetupError(f"The outgoing number {number or accounts.caller_id(account)} was not found in Smartflo's number list. Numbers on the account: {shown}. "
                     "If one of these is the right one, ask IT to run set-smartflo.sh did <id>.")


def numbers_for_screen(client):
    """The outgoing numbers on a Smartflo account, as [{"id", "number"}], so the Head can pick one for a campaign."""
    out, seen = [], set()
    for d in walk_dicts(client.list_my_numbers()):
        if d.get("id") in (None, "") or not ("did" in d or "alias" in d):
            continue
        number = "".join(c for c in str(d.get("did") or d.get("alias") or d.get("name") or "") if c.isdigit())
        if number and number not in seen:
            seen.add(number)
            out.append({"id": str(d["id"]), "number": number})
    return out


def campaign_body(camp, list_id, disposition_list_id, agent_ids, did_id, name=None):
    body = dict(CAMPAIGN_DEFAULTS)
    body.update({
        "name": name or clean_name(camp.label, "CRM", SMARTFLO_NAME_MAX), "description": clean_name(name or camp.label, "Collections CRM campaign", 200),
        "outbound_caller_id": [str(did_id)],
        "lead_list_map": [{"list_id": str(list_id), "list_status": "1"}],
        "disposition_list": str(disposition_list_id),
        "agent": agent_ids,
    })
    return body


def provision_campaign(camp, client):
    """Make the lead list and the dialler campaign for one CRM campaign and save their ids on it."""
    if camp.configured:
        raise SetupError("This campaign already has its Smartflo ids.")
    steps = []
    acct = camp.account
    dlist = outcome_list_id(acct)
    if not dlist:
        # Smartflo wants an outcome list on every campaign and an outcome for every answered call. The agent still saves the outcome
        # once, on the CRM customer page; the CRM passes it on. So the list is made here, without a separate step for the Admin.
        out = provision_outcomes(client, acct)
        dlist = out["list_id"]
        steps.extend(out["steps"])
    roles = [Role.MKT_AGENT] if camp.team == "marketing" else [Role.AGENT, Role.HEAD, Role.ADMIN]    # each team's campaign carries only that team's agents
    if acct == accounts.MAIN:
        logins = [(p.user_id, p.smartflo_email) for p in DialerProfile.objects.exclude(smartflo_email="")]
    else:
        logins = [(p.user_id, p.login_id) for p in AccountLogin.objects.filter(account=acct).exclude(login_id="")]
    profiles = {login.strip().lower(): uid for uid, login in logins if User.objects.filter(pk=uid, is_active=True, role__in=roles).exists()}
    agent_ids = sorted({int(d["id"]) for d in _smartflo_users(client) if str(d.get("login_id", "")).strip().lower() in profiles
                        and str(d.get("id", "")).isdigit()})
    if not agent_ids:
        raise SetupError("No CRM agent could be matched to a Smartflo user in this account. Fill in each agent's Smartflo login id for it under Setup first.")

    list_name = clean_name(camp.label, "CRM", SMARTFLO_NAME_MAX)
    list_id = camp.smartflo_list_id or find_id(client.list_lead_lists(), name=list_name)
    if list_id:
        steps.append("The lead list already exists in Smartflo; using it.")
    else:
        try:
            client.create_lead_list(list_name, clean_name(camp.label, "Customers for", 200), LEAD_FIELDS)
        except SmartfloError as exc:
            raise SetupError(f"Smartflo would not create the lead list “{list_name}”. {exc}") from exc
        list_id = find_id(client.list_lead_lists(), name=list_name)
        if not list_id:
            raise SetupError("Smartflo created the lead list but did not say which id it has. Copy it from Smartflo and enter it by hand.")
        steps.append("Created the lead list in Smartflo (columns: Phone Number, Name, Account ID).")
    camp.smartflo_list_id = list_id
    camp.save(update_fields=["smartflo_list_id"])

    name = clean_name(camp.label, "CRM", SMARTFLO_NAME_MAX)
    cid = find_id(client.list_campaigns(), name=name)
    if cid:
        steps.append("A Smartflo campaign with this name already exists; using it.")
    else:
        body = campaign_body(camp, list_id, dlist, agent_ids, caller_did_id(client, camp.caller_id, acct))
        try:
            client.create_campaign(body)
        except SmartfloError as exc:
            raise SetupError(f"Smartflo would not create the campaign “{name}”. {exc} (The lead list was made and is kept; "
                             f"press Create in Smartflo again after fixing this.)") from exc
        cid = find_id(client.list_campaigns(), name=name)
        if not cid:
            raise SetupError("Smartflo created the campaign but did not say which id it has. The lead list id was saved; "
                             "copy the campaign id from Smartflo and enter it by hand.")
        steps.append(f"Created the dialler campaign in Smartflo with {len(agent_ids)} agent(s).")
    camp.smartflo_campaign_id = cid
    camp.save(update_fields=["smartflo_campaign_id"])
    return {"campaign_id": cid, "list_id": list_id, "agents": len(agent_ids), "steps": steps}


def agent_route_name(camp, user):
    """The name of an agent's campaign and list in Smartflo: letters, digits and spaces only, and unique per agent (the CRM user id ends it)."""
    return clean_name(f"{camp.label} {user.name or user.email.split('@')[0]}", "CRM", 50).rstrip() + f" {user.pk}"


def provision_agent_route(camp, user, client):
    """Make (or adopt) the lead list and the dialler campaign for one agent in one campaign, with only that agent attached, and remember
    their ids. Safe to run again: whatever already exists in Smartflo under the agent's name is used, not made twice."""
    from .models import AgentRoute

    acct = camp.account
    route = AgentRoute.objects.filter(campaign=camp, user=user, account=acct).first()
    if route:
        return route
    profile = accounts.profile_for(user, acct)
    if not (profile and profile.smartflo_email.strip()):
        raise SetupError(accounts.not_ready_text(acct))
    want = profile.smartflo_email.strip().lower()
    agent = next((d for d in _smartflo_users(client) if str(d.get("login_id", "")).strip().lower() == want and str(d.get("id", "")).isdigit()), None)
    if agent is None:
        raise SetupError("Smartflo has no user with your login id. Ask the Admin to check it under Campaigns, Setup.")
    dlist = outcome_list_id(acct)
    if not dlist:
        dlist = provision_outcomes(client, acct)["list_id"]
    name = agent_route_name(camp, user)
    list_id = find_id(client.list_lead_lists(), name=name)
    if not list_id:
        try:
            client.create_lead_list(name, clean_name(f"{camp.label} customers of {user.name}", "", 200), LEAD_FIELDS)
        except SmartfloError as exc:
            raise SetupError(f"Smartflo would not create your lead list. {exc}") from exc
        list_id = find_id(client.list_lead_lists(), name=name)
        if not list_id:
            raise SetupError("Smartflo made your lead list but did not say which id it has. Ask the Admin to look in Smartflo.")
    cid = find_id(client.list_campaigns(), name=name)
    if not cid:
        try:
            client.create_campaign(campaign_body(camp, list_id, dlist, [int(agent["id"])], caller_did_id(client, camp.caller_id, acct), name=name))
        except SmartfloError as exc:
            raise SetupError(f"Smartflo would not create your campaign. {exc}") from exc
        cid = find_id(client.list_campaigns(), name=name)
        if not cid:
            raise SetupError("Smartflo made your campaign but did not say which id it has. Ask the Admin to look in Smartflo.")
    return AgentRoute.objects.create(campaign=camp, user=user, smartflo_campaign_id=str(cid), smartflo_list_id=str(list_id), smartflo_name=name, account=acct)
