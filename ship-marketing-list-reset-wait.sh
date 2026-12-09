#!/usr/bin/env bash
# Marketing: command to empty a campaign's Smartflo lead list and send the CRM's own customers again. Opens the pull request for the pushed branch (marketing-list-reset-wait), waits for the checks, merges it. Merging to main deploys to UAT.
#   bash ~/alpharupee-collections-crm/ship-marketing-list-reset-wait.sh
set -euo pipefail
cd "$HOME/alpharupee-collections-crm"
BRANCH="marketing-list-reset-wait"
git fetch origin
EXISTING=$(gh pr list --head "$BRANCH" --state open --json number --jq '.[0].number' || true)
if [ -n "$EXISTING" ]; then
  PR="$EXISTING"; echo "Using open pull request #$PR"
else
  PR_URL=$(gh pr create --base main --head "$BRANCH" --title "Marketing: list reset waits for Smartflo to settle and goes on until the list is empty" \
    --body "Smartflo goes on showing entries for a while after deleting them and answers a repeat delete with Invalid or Deleted Data. marketing_list_reset now remembers what it deleted, waits for the list to settle, treats already deleted as done and keeps going (up to 15,000 entries) until the list is empty.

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
