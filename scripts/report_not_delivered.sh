#!/usr/bin/env bash
# One comment a day on the public "Daily Feed report" issue when a report could not be sent to the
# private reports repository. Says only that, never what the report contains.
set -euo pipefail
what="$1"
marker="<!-- report-not-delivered:$what -->"
number="$(gh issue list --state open --limit 100 --json number,title \
  --jq 'map(select(.title == "Daily Feed report")) | .[0].number // empty')"
if [ -z "$number" ]; then
  url="$(gh issue create --title "Daily Feed report" --body "Artfolio Feed alarms.")"
  number="${url##*/}"
fi
today="$(date -u +%F)"
seen="$(gh api "repos/$GH_REPO/issues/$number/comments?since=${today}T00:00:00Z&per_page=100" \
  | jq --arg marker "$marker" 'map(select(.body | contains($marker))) | length')" || seen=0
if [ "${seen:-0}" -gt 0 ]; then echo "Already said today"; exit 0; fi
gh issue comment "$number" --body "$marker
Artfolio $what gizli rapor deposuna gönderilemedi. Büyük olasılıkla \`ARTFOLIO_REPORTS_TOKEN\` eksik ya da süresi dolmuş; yenileme adımları \`docs/AUTOPILOT.md\` içinde."
