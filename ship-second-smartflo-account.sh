#!/usr/bin/env bash
# Second Smartflo account (8065) and the caller ID per campaign. Opens the pull request for the pushed branch (second-smartflo-account), waits for the checks, merges it. Merging to main deploys to UAT.
#   bash ~/alpharupee-collections-crm/ship-second-smartflo-account.sh
set -euo pipefail
cd "$HOME/alpharupee-collections-crm"
BRANCH="second-smartflo-account"
git fetch origin
EXISTING=$(gh pr list --head "$BRANCH" --state open --json number --jq '.[0].number' || true)
if [ -n "$EXISTING" ]; then
  PR="$EXISTING"; echo "Using open pull request #$PR"
else
  PR_URL=$(gh pr create --base main --head "$BRANCH" --title "Dialler: a second Smartflo account (8065) and the outgoing number per campaign" \
    --body "Each Collections campaign dials from one of two Smartflo accounts (the 1600 account or a second, separate 8065 account with its own token, agents, lists, campaigns and outcome list). The Head moves a campaign between them and picks its outgoing number (Campaigns > Number / account); the Admin enters each agent's second login id under Setup. Agents sign in with their login for the campaign's account. Second token is set with set-smartflo.sh alt-on. Migration 0012. See docs/SECOND_SMARTFLO_ACCOUNT.md.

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
