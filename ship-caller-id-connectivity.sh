#!/usr/bin/env bash
# MIS: connectivity per caller ID. Opens the pull request for the pushed branch (caller-id-connectivity), waits for the checks, merges it. Merging to main deploys to UAT.
#   bash ~/alpharupee-collections-crm/ship-caller-id-connectivity.sh
set -euo pipefail
cd "$HOME/alpharupee-collections-crm"
BRANCH="caller-id-connectivity"
git fetch origin
EXISTING=$(gh pr list --head "$BRANCH" --state open --json number --jq '.[0].number' || true)
if [ -n "$EXISTING" ]; then
  PR="$EXISTING"; echo "Using open pull request #$PR"
else
  PR_URL=$(gh pr create --base main --head "$BRANCH" --title "MIS: connectivity per caller ID (dialled, customer picked up, connect rate)" \
    --body "pull_calls (every 5 minutes) now also keeps every outbound dialler call of each Smartflo account without the customer number (CallStat, migration 0013). MIS gets a Connectivity by caller ID section: dialled, customer picked up, connect rate, taken by an agent, average talk, by campaign and per day, with a Collections / Marketing / Both switch.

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
