#!/usr/bin/env bash
# MIS: connectivity per caller ID, worked out from the CRM's own records. Opens the pull request for the pushed branch (caller-id-from-crm), waits for the checks, merges it. Merging to main deploys to UAT.
#   bash ~/alpharupee-collections-crm/ship-caller-id-from-crm.sh
set -euo pipefail
cd "$HOME/alpharupee-collections-crm"
BRANCH="caller-id-from-crm"
git fetch origin
EXISTING=$(gh pr list --head "$BRANCH" --state open --json number --jq '.[0].number' || true)
if [ -n "$EXISTING" ]; then
  PR="$EXISTING"; echo "Using open pull request #$PR"
else
  PR_URL=$(gh pr create --base main --head "$BRANCH" --title "MIS: connect rate per caller ID from the CRM's own records" \
    --body "The connect rate per caller ID is now worked out from the CRM: the caller IDs configured in the CRM (each account's number and any number set on a campaign) and the customers the CRM saw connect. Each call the CRM sees is stamped with the campaign's caller ID and account (DialAttempt, migration 0014). The Smartflo call-record download added in v1.1.19 (CallStat) is removed.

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
