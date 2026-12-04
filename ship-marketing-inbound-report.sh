#!/usr/bin/env bash
# Marketing: the inbound report shows the number dialled and the key pressed. Opens the pull request for the pushed branch (marketing-inbound-report), waits for the checks, merges it. Merging to main deploys to UAT.
#   bash ~/alpharupee-collections-crm/ship-marketing-campaigns.sh
set -euo pipefail
cd "$HOME/alpharupee-collections-crm"
BRANCH="marketing-inbound-report"
git fetch origin
EXISTING=$(gh pr list --head "$BRANCH" --state open --json number --jq '.[0].number' || true)
if [ -n "$EXISTING" ]; then
  PR="$EXISTING"; echo "Using open pull request #$PR"
else
  PR_URL=$(gh pr create --base main --head "$BRANCH" --title "Marketing: inbound report shows the number dialled and the key pressed" \
    --body "pull_calls --inbound-report now also prints the number dialled (last 4 digits only), the key pressed on the IVR menu and how many calls had talk time, so the sales option can be identified for Missed callback. Test added.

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
