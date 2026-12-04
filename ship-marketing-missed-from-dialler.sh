#!/usr/bin/env bash
# Marketing: Missed callback comes from dialler calls the customer answered with no agent free. Opens the pull request for the pushed branch (marketing-missed-from-dialler), waits for the checks, merges it. Merging to main deploys to UAT.
#   bash ~/alpharupee-collections-crm/ship-marketing-missed-from-dialler.sh
set -euo pipefail
cd "$HOME/alpharupee-collections-crm"
BRANCH="marketing-missed-from-dialler"
git fetch origin
EXISTING=$(gh pr list --head "$BRANCH" --state open --json number --jq '.[0].number' || true)
if [ -n "$EXISTING" ]; then
  PR="$EXISTING"; echo "Using open pull request #$PR"
else
  PR_URL=$(gh pr create --base main --head "$BRANCH" --title "Marketing: Missed callback comes from dialler calls the customer answered with no agent free" \
    --body "Missed callback no longer reads the inbound IVR (those calls are not wanted). A Marketing campaign call the customer picked up (a Customer step marked Answered in the call flow) but no agent took (dropped, or hung up while waiting) now becomes a Missed callback case with the customer name and offer of the application they were rung about. One case per customer for 3 days; closed when an agent later speaks to them or after 4 days; customers with an active loan are skipped. While the Missed callback campaign runs, its customers are not rung by the source campaign. Removes the inbound pull, MARKETING_SALES_MATCH and the inbound report. Migration 0008 adds UnansweredCall.customer_answered.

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
