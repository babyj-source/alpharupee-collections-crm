# A second Smartflo account (the 8065 number) and the caller ID per campaign

## What it does
- The CRM can dial from two separate Smartflo accounts: the first (the 1600 number, `SMARTFLO_API_TOKEN`) and a second one (the 8065 number, `SMARTFLO_ALT_API_TOKEN`). Each account has its own agents (login ids and agent numbers), lead lists, dialler campaigns and call-outcome list.
- Each Collections campaign dials from ONE account at a time. The Head (or Admin) moves a campaign from one account to the other, and picks the outgoing number from the numbers on that account: Campaigns > Campaigns > "Number / account".
- Agents have a second login: Campaigns > Setup > pick the account tab > fill in the login id and agent number for each agent. When an agent starts a campaign, the CRM signs them in to the campaign's account with their login for it; the agent types that account's Smartflo password.
- Marketing campaigns stay on the first account.

## Server steps (once, as the deploy user)
```
bash /opt/crm/current/server-tools/set-smartflo.sh alt-on                       # hidden prompt for the second account's token
bash /opt/crm/current/server-tools/set-smartflo.sh alt-caller 8065882198        # its default outgoing number
bash /opt/crm/current/server-tools/set-smartflo.sh alt-label "8065 account"     # optional name on the screens
```
The second account appears on the screens only once its token is set. `alt-off` removes the token again.

## Then, in the CRM
1. Admin: Campaigns > Setup, tab "8065 account": press "Test connection", then "Create outcomes in Smartflo" (each account has its own outcome list), then add each agent's second login id and agent number.
2. Head: Campaigns > Campaigns > "Number / account" on a campaign: choose the account and the number, Save. Everyone must have pressed Stop on that campaign first.
3. If the campaign has no Smartflo campaign in the new account yet, it is switched off by the move. Admin presses "Create in Smartflo" (or the agent's own campaign is made at their first start for a per-agent campaign), then the Head switches it on.

## How it works
- `Campaign.account` ("main" or "alt"). The Smartflo campaign and list ids a campaign has in the account it is NOT on are kept in `CampaignSlot`, so moving back does not make a second copy. Per-agent campaigns (`AgentRoute`) carry their account.
- Agents' second logins are `AccountLogin` rows (the first account's stay on `DialerProfile`).
- `DispositionMap` is per account (outcome ids differ); the outcome list id is stored as `disposition_list_id` (first account) and `disposition_list_id_alt`.
- The Smartflo client is made per account (`views.get_client(account)`); click-to-call, live calls, hang-up and outcomes follow the account of the agent's running session. Call log: pick the account; a recording is looked for in each account.
- Moving a campaign deletes today's "already sent" marks so today's customers are sent again to the new account's list.

## Not verified against the live Smartflo
The change of a running campaign's outgoing number uses `PUT /v1/dialer/campaign/<id>` with `outbound_caller_id: [<number id>]` (the same field used when the campaign is created). If Smartflo refuses it the screen says so and the CRM keeps the choice; change the number in Smartflo too, or ask for the field name.
