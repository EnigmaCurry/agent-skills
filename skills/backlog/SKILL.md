---
name: backlog
description: Show, capture, or pick up work from this project's backlog — a per-project SQLite task queue that is safe to share between concurrent agent sessions. Use when the user types /backlog, asks what is on the backlog, wants to record follow-up work for later, or wants to pick up the next queued task.
arguments: [action]
allowed-tools: Bash(${CLAUDE_SKILL_DIR}/backlog:*)
---

A per-project task queue backed by SQLite, safe for several agent sessions at
once. The CLI lives next to this file:

- `${CLAUDE_SKILL_DIR}/backlog` — run `backlog --help` for the full interface

It is SQLite rather than a markdown file for one reason: two agents doing
read-modify-write on a text file silently lose each other's items. Here writers
serialise, and work is taken with an atomic claim so two sessions can never pick
up the same task.

The database is per git repository — shared across branches, subdirectories and
worktrees, separate per repo — and lives outside the repo in
`${XDG_DATA_HOME:-~/.local/share}/claude-skills/backlog/<repo-slug>/backlog.db`.
It is machine-local; it does not sync between machines.

Interpret `$action` as follows. If it is empty, list.

## list — `backlog list`

Show what is open, highest priority first. If an item is `active` under another
owner, say so rather than offering it as something to start.

## add `<description>` — capture without derailing

Run `backlog add "<subject>"` with:

- the subject as a short imperative phrase
- `-n` with the **reasoning**: why this matters, what you just learned that makes
  it worth doing, what breaks if it is skipped, which approach already looked
  wrong. This is the entire point of the backlog. Write the paragraph now, while
  the context is live, so a later session does not have to rediscover it. Several
  sentences is correct; one terse clause is not.
- `-t` with tags from the area of the code (`audio`, `pipewire`, `e2e`, …)
- `-r` with `file:line` pointers to the relevant code
- `-p P1` if it blocks something, `P3` for a nice-to-have, otherwise omit

Then confirm in a single line and **return to whatever you were doing**. Capture
is a side effect, never a change of task.

## next — claim the top item

`backlog next` atomically claims the highest-priority free item for this session,
so no other agent can take it. Read the note before planning. If it reports the
backlog is clear, say so.

## `<id>` — claim a specific item

`backlog claim <id>`, then start. If the claim is refused another session owns
it: report that and pick something else. Never start on an item that `list`
merely shows as `pending` without claiming it first.

## done / drop / release / note

- `backlog done <id>` — finished. First `add` any follow-ups the work turned up.
- `backlog drop <id>` — abandon the item.
- `backlog release <id>` — put a claimed item back without completing it.
- `backlog note <id> <text>` — append to the reasoning; never overwrites.

## Housekeeping

- `backlog sweep` frees items whose owner went quiet for `BACKLOG_LEASE_MIN`
  minutes (default 120), so a crashed session cannot park work forever. `next`
  sweeps first, so this is rarely needed by hand.
- `backlog export [path]` writes a readable, diffable `BACKLOG.md` snapshot.
- `backlog where` prints the resolved database path.

If a command reports there is no backlog for this project, offer to run
`backlog init`. Do not create one unasked.
