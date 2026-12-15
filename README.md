# agent-skills

Custom skills for [Claude Code](https://claude.ai/code) and
[OpenCode](https://opencode.ai).

Designed for use with the `claude` and `opencode` profiles from
[nixos-vm-template](https://github.com/EnigmaCurry/nixos-vm-template),
which provide a ready-made environment with all required dependencies
pre-installed.

## Install

### Claude Code: as a plugin

This repo is its own plugin marketplace, so no cloning or symlinking:

```bash
claude plugin marketplace add EnigmaCurry/agent-skills
claude plugin install agent-skills@enigmacurry
```

Or from inside a session: `/plugin marketplace add EnigmaCurry/agent-skills`,
then `/plugin install agent-skills@enigmacurry`.

The skills then answer to both `/share` and `/agent-skills:share`, and
`claude plugin details agent-skills` prints the component inventory and
the token cost (currently ~221 tokens always-on across the three).

To update an installed copy, `claude plugin update agent-skills`. That
only picks up a new `version` in `.claude-plugin/plugin.json`, so bump
it when publishing a change worth pushing out.

### OpenCode, or any other harness: symlink

Paste the following prompt into a fresh agent session to bootstrap the
skills onto a new machine (customize as needed):

```
Clone and install my agent-skills. Clone the repo to
~/git/vendor/enigmacurry/agent-skills, then symlink the skills/
directory to the agent skills path (create parent dirs if needed).
If the repo or symlink already exists, skip that step. Print the
list of installed skills when done. Remind me to restart the
agent session so the new slash commands are loaded.

The skills path depends on the agent:

  Claude Code: ~/.claude/skills
  OpenCode:    ~/.config/opencode/skills
               (OpenCode also reads ~/.claude/skills, so one
                symlink there covers both agents)
  Generic:     Whatever skills dir the harness uses

git clone https://github.com/EnigmaCurry/agent-skills ~/git/vendor/enigmacurry/agent-skills
ln -sfn ~/git/vendor/enigmacurry/agent-skills/skills ~/.claude/skills
```

Pick one method or the other. Installing the plugin *and* symlinking
`skills/` loads every skill twice.

Note that the symlink method installs `skills/` only, so it does **not**
pick up `hooks/`. Every skill still answers when you type it, but
`/backlog`'s unprompted capture — a `SessionStart` hook — will be
missing. On a symlink install, either copy the rule in
`hooks/session-start.sh` into your agent's always-on instructions, or
accept that capture only happens when you ask for it.

## Skills

### /share

Export the current conversation as a styled HTML page, scan it for
secrets, and — after you approve — upload it to an S3-compatible bucket
via rclone and return a public URL. First run walks you through rclone
remote and bucket configuration. Never self-invoked, and the upload
itself is deliberately left out of `allowed-tools` so publishing always
prompts.

### /backlog

A per-project task queue for work you notice but should not stop to do.
Backed by SQLite rather than a markdown file, because two agents doing
read-modify-write on a text file silently lose each other's items; here
writers serialise and work is taken with an atomic claim, so two
sessions can never pick up the same task. A lease releases items whose
owner went quiet, so a crashed session cannot park work forever.

Usage: `/backlog` to list, `/backlog add <thing>` to capture,
`/backlog next` to claim the top item, `/backlog done <id>` to close it.
Run `skills/backlog/backlog --help` for the full CLI.

The database is per git repository — shared across branches,
subdirectories and worktrees, separate per repo — and lives outside the
repo in `${XDG_DATA_HOME:-~/.local/share}/claude-skills/backlog/<slug>/`.
It is machine-local: installing this plugin reproduces the tool on a new
machine, not the items. `backlog init` creates one; nothing is created
implicitly.

Needs `sqlite3` on `PATH`, or `nix` (it falls back to
`nix build nixpkgs#sqlite` and caches the resolved path), or
`BACKLOG_SQLITE` pointing at a binary.

### /copyparty

Copy a file or folder to a [copyparty](https://github.com/9001/copyparty)
server over WebDAV and get its URL back. Uses an rclone `webdav` remote
(`vendor=owncloud`, so modification times are kept). First-time setup
prints a one-liner that you run yourself with `!`, so the password is
read silently and never passes through the agent. Uploads use
`rclone copy`, never `sync`, so nothing on the server is deleted, and an
existing file is only replaced when you say so (`--overwrite`).

Needs `rclone` and `jq` on `PATH`.

### /publish

Publish a document or file to the web and get the link back, with
[s3-publish.el](https://github.com/EnigmaCurry/s3-publish.el)'s `s3p`.
Org and Markdown become styled HTML pages; anything else is uploaded as
it is. There are two modes, each its own bucket:

- **Temporary** (the default): your private, self-emptying profile (the
  one with a `lifetime`, e.g. `7d`). You get a signed link, and the page
  and its link both expire on their own.
- **Permanent** (when you ask for it): your public profile that keeps no
  feed. You get a plain link that never expires and is listed nowhere,
  so only people given the long random URL can find it.

A profile that keeps a feed is never used. Markdown the agent writes is
piped on stdin and saved under `~/.local/share/publish/`; an existing
file is published in place, and publishing it again replaces the page.
`publish list` shows what is in a bucket, `publish sign` makes a fresh
temporary link, and `publish delete` takes a page down.

On a new machine, `publish check` walks you through setup: it clones
s3-publish.el, adds each bucket's profile to your s3-publish settings
(your Emacs custom file if it has profiles, else
`~/.config/publish/s3-publish-settings.el`), and prints a one-liner that
*you* run with `!` to store the access key and secret in `~/.authinfo`,
so the keys never pass through the agent. The temporary bucket needs a
lifecycle rule, and the permanent one needs file listing restricted;
`check` tests the latter.

Needs `emacs`, `s3cmd`, `jq`, `git` and `curl` on `PATH`.

### /rust-axum-template

Clone the [rust-axum-template](https://github.com/EnigmaCurry/rust-axum-template)
and instantiate it as a new project. Usage: `/rust-axum-template my-app`

### /git-deploy

Clone a git repository with deploy key authentication. Wraps the
[git deploy](https://blog.rymcg.tech/blog/linux/git-extensions/#git-deploy)
command. Defaults bare repo names to the `EnigmaCurry` GitHub org.
Usage: `/git-deploy some-repo` or `/git-deploy https://github.com/user/repo`

## Structure

Each skill is a directory under `skills/` containing a `SKILL.md`, plus
any scripts it needs:

```
.claude-plugin/
  marketplace.json  # catalog; lists this repo as one plugin
  plugin.json       # plugin metadata (name, version, author)
hooks/
  hooks.json        # event -> command wiring
  session-start.sh  # injects the backlog capture rule, when one exists
skills/
  backlog/
    SKILL.md        # skill prompt
    backlog         # the sqlite-backed CLI
  git-deploy/
    SKILL.md
  copyparty/
    SKILL.md
    copyparty       # rclone WebDAV wrapper
  rust-axum-template/
    SKILL.md
  share/
    SKILL.md        # skill prompt
    export.py       # JSONL → HTML conversion
    upload.sh       # rclone upload
```

The repo root is both the marketplace and the single plugin it lists —
the entry's `source` is `"./"` — so `skills/` stays at the top level
and the symlink install keeps working unchanged. Validate any edit to
either manifest with `claude plugin validate ./ --strict`.

`SKILL.md` opens with YAML frontmatter — `name` and `description` (how
the agent decides to invoke it), optional `arguments` for `$named`
substitution, `allowed-tools` to pre-approve the commands the skill
runs, and `disable-model-invocation: true` for skills that should only
ever run when you type them. The body is the prompt, loaded on
invocation. Scripts are referenced through `${CLAUDE_SKILL_DIR}`, which
expands to the skill's own directory.

`hooks/hooks.json` wires plugin-wide hooks. The `SessionStart` entry runs
`session-start.sh`, which injects the backlog capture rule as session
context — the part that makes capture happen without being asked, since
a skill body only loads when invoked. It prints nothing unless the
current project already has a backlog, so the cost (~200 tokens) is paid
only where there is something to capture into. Hook scripts are
referenced through `${CLAUDE_PLUGIN_ROOT}`, and resolve their own
location as a fallback.

Custom commands were merged into skills, so a flat
`~/.claude/commands/<name>.md` still works — but the directory form is
preferred, since it can bundle scripts and reference files that cost no
context until the skill runs.
