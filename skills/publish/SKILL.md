---
name: publish
description: Publish Markdown as a temporary web page (gone after 7 days) and get back its link; also sets a new machine up for it (installs s3-publish.el, writes the bucket profile, stores the S3 keys). Use when the user asks to publish, post or share a document, notes, a write-up or some Markdown "temporarily", "for a week", as a quick link, or just says /publish. For permanent publishing or listing, use the s3-publish skill instead.
allowed-tools: Bash(${CLAUDE_SKILL_DIR}/publish:*)
---

Turns Markdown into a styled HTML page in the user's **self-emptying S3
bucket** and returns a signed link. The bucket deletes everything 7 days
after upload, and the link expires with it, so nothing needs cleaning up.

Everything goes through the wrapper next to this file, which drives
[s3-publish.el](https://github.com/EnigmaCurry/s3-publish.el)'s `s3p`:

- `${CLAUDE_SKILL_DIR}/publish --help`

Output is JSON on stdout. A failure exits non-zero with `{"error": "..."}`.

## 0. Is this machine set up?

Just publish. If it fails with an error saying to run `publish check`, or
if the user asks to set up, run `publish check`. It returns `{"ok",
"next", "missing", ...}`: do what `next` says, then check again, until
`ok` is true. The steps, in order:

1. **Missing programs** (`missing`): `emacs`, `s3cmd`, `jq`, `git`. Tell
   the user what to install. On NixOS they can be used without
   installing via `nix shell nixpkgs#emacs nixpkgs#s3cmd ...`, but they
   must be on `PATH` when the skill runs, so a permanent install is
   better.
2. **`publish install`** clones s3-publish.el (public, over https) into
   `~/git/vendor/enigmacurry/s3-publish.el`. Ask before cloning.
3. **`publish setup ENDPOINT`** writes the bucket profile to
   `~/.config/publish/s3-publish-settings.el`. Ask the user for the
   bucket's endpoint, e.g. `https://my-scratch.nyc3.digitaloceanspaces.com`
   (the bucket name is its first label; `--bucket` if not), and its
   lifetime if not 7 days (`--lifetime`). Machines whose Emacs custom
   file already has an s3-publish profile with a `:lifetime` skip this
   step.
4. **Credentials.** `publish setup-command` prints a one-liner. **Do not
   run it, and never ask the user to paste keys into the chat.** Show
   it to the user and ask them to run it themselves by typing `!`
   followed by the command at the prompt: it reads the access key and
   (without echoing) the secret key, and adds them to `~/.authinfo`
   (mode 600) as `machine s3-publish-PROFILE login ... password ...`.
   If the bucket then rejects them, `check` says so: the user must fix
   that line in `~/.authinfo` themselves.

The bucket's 7-day lifecycle rule is set on the bucket, not the
machine: an existing bucket already has it. For a **new** bucket, tell
the user to add one (in s3-publish.el: `M-x s3-publish-bucket-lifecycle`,
or `s3cmd expire --expiry-days=7 s3://BUCKET`) — without it, nothing is
deleted and only the links expire.

## 1. Publishing

- **Markdown you write** (a summary, a report, notes from this session):
  pipe it on stdin. It is saved as a new file under `~/.local/share/publish/`
  (named from its first heading), so each publish gets its own URL.

  ```
  ${CLAUDE_SKILL_DIR}/publish <<'EOF'
  # Title
  ...
  EOF
  ```

  Start the document with a `# Heading`: it becomes the page title and
  the file name. Or pass `--title T`.

- **An existing `.md` file:** `publish FILE`. It is published where it
  is, so images it references by relative path come along. Publishing
  the same file again **replaces** the page (same URL, a fresh 7 days).

The output is `{"url", "expires", "file", "profile", "keys", "images"}`.
The profile is picked automatically: the one s3-publish profile with a
`lifetime`. If there are several, the error says so — ask the user which
one and pass `--profile P`.

## 2. Reporting

Give the user the `url` and when it expires (`expires`, in their local
time — e.g. "until Wed Dec 16, 10:33 PM"). Say plainly that the page is
temporary. Do not claim success on an error; report the `error`.

The link is unlisted but **anyone who has it can read the page** until
it expires. If the content looks sensitive (credentials, personal data,
anything internal) and the user did not clearly ask to share it,
confirm first.

## 3. Taking it down early

`publish delete TARGET` with the `file` or `url` that publishing
printed deletes the page and its source. Confirm with the user first,
then report the keys deleted.
