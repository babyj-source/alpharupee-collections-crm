#!/usr/bin/env bash
# Smartflo: an account with no campaigns yet is an empty list. Opens the pull request for the pushed branch (smartflo-empty-list), waits for the checks, merges it. Merging to main deploys to UAT.
#   bash ~/alpharupee-collections-crm/ship-smartflo-empty-list.sh
set -euo pipefail
cd "$HOME/alpharupee-collections-crm"
BRANCH="smartflo-empty-list"
git fetch origin
EXISTING=$(gh pr list --head "$BRANCH" --state open --json number --jq '.[0].number' || true)
if [ -n "$EXISTING" ]; then
  PR="$EXISTING"; echo "Using open pull request #$PR"
else
  PR_URL=$(gh pr create --base main --head "$BRANCH" --title "Smartflo: an account with no campaigns yet is an empty list, not an error" \
    --body "Smartflo answers a list call on an account that has none yet with 422 No dialer Campaign Found. The CRM treated that as a failure, so an agent starting a campaign on the new 8065 account got Smartflo would not make your campaign. Such a refusal on a list call is now an empty list (other refusals are still errors).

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
