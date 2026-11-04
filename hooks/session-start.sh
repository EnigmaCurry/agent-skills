#!/usr/bin/env bash
# SessionStart: if this project has a backlog, teach the session to use it.
#
# Silent in projects with no backlog, so the always-on cost is paid only where
# there is actually something to capture into.
set -euo pipefail

root=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
CLI="$root/skills/backlog/backlog"
if [[ ! -x $CLI && -n ${CLAUDE_PLUGIN_ROOT:-} ]]; then
  CLI="$CLAUDE_PLUGIN_ROOT/skills/backlog/backlog"
fi
[[ -x $CLI ]] || exit 0

# 'where' only resolves the path; it does not create anything.
DB=$("$CLI" where 2>/dev/null) || exit 0
[[ -n $DB && -f $DB ]] || exit 0

read -r -d '' RULE <<TXT || true
This project has a backlog: $CLI (--help for the interface).

- Notice real work that is out of scope? Capture it rather than doing or
  dropping it: backlog add '<subject>' -n '<why>' -t <tags> -r <file:line>.
  Say so in one line and carry on -- do not derail, do not ask first.
- The -n note is the point. Write it for a reader with none of your context:
  what you learned, what breaks without it, what already looked wrong.
- Before starting fresh work, run backlog list and say whether anything open
  bears on it.
- Other sessions may share this backlog. Take work with backlog next or
  backlog claim <id>, never by starting on an item list shows as pending.
  Close with backlog done <id>, adding any follow-ups it turned up.
TXT

# JSON-escape without depending on python or jq
esc=${RULE//\\/\\\\}
esc=${esc//\"/\\\"}
esc=${esc//$'\t'/\\t}
esc=${esc//$'\r'/}
esc=${esc//$'\n'/\\n}

printf '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"%s"}}\n' "$esc"
