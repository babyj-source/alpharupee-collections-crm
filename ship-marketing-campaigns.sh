#!/usr/bin/env bash
# Marketing: three new campaigns (Missed callback sales, Repeat closed loan, Call back). Opens the pull request for the pushed branch (marketing-three-campaigns), waits for the checks, merges it. Merging to main deploys to UAT.
#   bash ~/alpharupee-collections-crm/ship-marketing-campaigns.sh
set -euo pipefail
cd "$HOME/alpharupee-collections-crm"
BRANCH="marketing-three-campaigns"
git fetch origin
EXISTING=$(gh pr list --head "$BRANCH" --state open --json number --jq '.[0].number' || true)
if [ -n "$EXISTING" ]; then
  PR="$EXISTING"; echo "Using open pull request #$PR"
else
  PR_URL=$(gh pr create --base main --head "$BRANCH" --title "Marketing: Missed callback (sales), Repeat (closed loan) and Call back campaigns" \
    --body "Adds three Marketing campaigns to the call-centre plan. Missed callback (sales): inbound calls through the sales option that were missed or abandoned, read from Smartflo call records by pull_calls (MARKETING_SALES_MATCH names the sales option); call at once, 2 hours later, last call on day 3 from 10:00; closed when the customer gets through. Repeat (closed loan): customers whose loan closed in the LMS in the last 7 days and who hold no active loan (LMS closed_on_value_date, status 2); rung on day 2 and day 5. Call back: customers an agent promised to ring, rung once the time has come (until the campaign runs in Smartflo they stay in their own campaign). The day limit of 3 calls now counts calls nobody answered, and a customer rung without success is sent to the Smartflo list again after 2 hours. sync_los also refreshes Repeat. Migration 0007 (choices only).

Not built yet: Risk block, do-not-contact, open complaints, cooling-off, 21 lifetime calls.

🤖 Generated with [Claude Code](https://claude.com/claude-code)

https://claude.ai/code/session_013snvi7DEkXU8UVfJkxZtuz")
  echo "$PR_URL"; PR=${PR_URL##*/}
fi
for i in $(seq 1 12); do [ -n "$(gh pr checks "$PR" 2>/dev/null || true)" ] && break; sleep 5; done
gh pr checks "$PR" --watch
gh pr merge "$PR" --squash --delete-branch --admin
git checkout main
git pull --ff-only
echo "Merged. UAT is deploying: gh run list --limit 3"
