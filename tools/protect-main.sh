#!/usr/bin/env bash
# Add a ruleset without overwriting any branch protection the owner already uses.
set -euo pipefail
repo=harryhoang011288/llm_server
endpoint="repos/$repo/rulesets"
name="LLM Server main checks"
existing=$(gh api --paginate "$endpoint" --jq '.[].name')
if grep -Fxq "$name" <<< "$existing"; then
    echo "Ruleset already exists. Review it in repository settings."
    exit 0
fi
gh api --method POST "$endpoint" --input - <<'JSON'
{
  "name": "LLM Server main checks",
  "target": "branch",
  "enforcement": "active",
  "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}},
  "rules": [
    {"type": "deletion"},
    {"type": "non_fast_forward"},
    {"type": "pull_request", "parameters": {
      "required_approving_review_count": 0, "dismiss_stale_reviews_on_push": false,
      "require_code_owner_review": false, "require_last_push_approval": false,
      "required_review_thread_resolution": false
    }},
    {"type": "required_status_checks", "parameters": {
      "strict_required_status_checks_policy": true,
      "required_status_checks": [
        {"context": "style, scripts, installer builds, tests"},
        {"context": "browser tests (Playwright + Chromium)"}
      ]
    }}
  ]
}
JSON
