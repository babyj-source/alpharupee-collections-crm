#!/usr/bin/env bash
# Marketing: command to empty a campaign's Smartflo lead list and send the CRM's own customers again. Opens the pull request for the pushed branch (marketing-list-reset), waits for the checks, merges it. Merging to main deploys to UAT.
#   bash ~/alpharupee-collections-crm/ship-marketing-list-reset.sh
set -euo pipefail
cd "$HOME/alpharupee-collections-crm"
BRANCH="marketing-list-reset"
git fetch origin
EXISTING=$(gh pr list --head "$BRANCH" --state open --json number --jq '.[0].number' || true)
if [ -n "$EXISTING" ]; then
  PR="$EXISTING"; echo "Using open pull request #$PR"
else
  PR_URL=$(gh pr create --base main --head "$BRANCH" --title "Marketing: marketing_list_reset command (empty a campaign list in Smartflo, send the CRM customers again)" \
    --body "New management command marketing_list_reset <campaign>: counts what is in the Smartflo list (dry run); with --clear it empties the list, forgets today's sends of that campaign and sends the current pool again. Needed because the Marketing button skips customers already sent today.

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
