---
name: publish
description: Publish a document or file to the web with s3-publish.el and get back its link — by default a temporary page (a signed link, gone after 7 days), or with "permanent" an unlisted public page whose link never expires. Org and Markdown become styled HTML pages. Also lists what is published, takes things down, re-signs links, and sets a new machine up (installs s3-publish.el, adds the bucket profiles, stores the S3 keys). Use when the user asks to publish, post, share, host or upload a document, notes, a write-up or a file, to get a link to a file, to see what they have published or take something down, or just says /publish.
allowed-tools: Bash(${CLAUDE_SKILL_DIR}/publish:*)
---

Publishes with the user's
[s3-publish.el](https://github.com/EnigmaCurry/s3-publish.el), in one of
two modes. Each mode is its own bucket (an s3-publish profile), picked
automatically:

| | **Temporary** (default) | **Permanent** (`--permanent`) |
|---|---|---|
| Bucket | private, self-emptying (a profile with a `lifetime`, e.g. `7d`) | public, **no feed**, no lifetime |
| Link | signed, expires | plain `https://`, never expires |
| Page | deleted when the lifetime is up | stays until deleted |
| Who can read it | anyone with the link, until it expires | anyone with the link, for good |

Either way the URL is long and random
(`.../3tz17-z98i7-vhpxq-o4tav-h7d27.html`) and listed nowhere: no feed,
no index, and the bucket does not list its files. A profile that keeps
a feed is **never used** — the wrapper refuses one even with
`--profile`.

Everything goes through the wrapper next to this file:

- `${CLAUDE_SKILL_DIR}/publish --help`

Output is JSON on stdout. A failure exits non-zero with `{"error": "..."}`.

## Which mode — temporary unless the user says otherwise

Use `--permanent` **only when the user asks for it**: "permanent",
"public", "that doesn't expire", "keep it up", or similar. Anything
else — "publish this", "share this", "a quick link", `/publish` — is
temporary. If it is unclear whether a link needs to outlive the week,
ask.

Unlisted is not private. **Anyone who has the link can read the page**
and pass it on; a permanent one stays readable until someone deletes
it. If the content looks sensitive (credentials, personal data, anything
internal) and the user did not clearly ask to share it, confirm first —
always, for a permanent page.

## 1. Publishing

- **Markdown you write** (a summary, a report, notes from this session):
  pipe it on stdin. It is saved as a new file under
  `~/.local/share/publish/` (named from its first heading), so each
  publish gets its own URL.

  ```
  ${CLAUDE_SKILL_DIR}/publish [--permanent] <<'EOF'
  # Title
  ...
  EOF
  ```

  Start the document with a `# Heading`: it becomes the page title and
  the file name. Or pass `--title T`.

  **Never write a table of contents into the document.** The page
  builds its own from the headings (a sidebar on a wide screen), so one
  in the Markdown shows up as a second, duplicate table of contents.
  That means no "Contents" / "Table of Contents" section, no list of
  links to the document's own sections (`- [Setup](#setup)`), and no
  `[TOC]` / `[[_TOC_]]` marker — in anything you write or generate for
  publishing, whether piped on stdin or saved to a file first. Give the
  document good headings instead: they are the table of contents.

- **An existing file:** `publish FILE [--permanent]`. Org (`.org`) and
  Markdown (`.md`, `.markdown`) become an HTML page, published together
  with their source, which the page links to; images they reference by
  relative path come along. Any other file is uploaded as it is.
  If a file the user wrote already has its own table of contents, do
  not edit it out on your own: mention that the page will show two, and
  offer to remove it.

The URL comes from the file's path and the bucket, so publishing the
same file again in the same mode **replaces** it at the same URL (a
temporary one gets a fresh lifetime). To update a page, republish the
`file` it was published from; to publish a variant without replacing
the first, use a different file. The two modes never share a URL.

- `--expires D` (temporary only; `30m`, `12h`, `3d`): a link that
  stops working sooner than the bucket's lifetime. The page itself still
  goes when the lifetime is up.
- `--run-code` (Org only) tangles and evaluates the document's code
  blocks. **That runs arbitrary programs on the user's machine: only
  when the user has explicitly said to run the document's code.** By
  default no code runs and source blocks are published as written.

The output is `{"url", "mode", "expires", "file", "profile", "keys",
"images"}`. `images` lists images uploaded beside a page because they
were too large to embed: mention them, since deleting the page keeps
them.

## 2. Reporting

Give the user the `url`, and say which kind it is:

- **Temporary:** when it expires (`expires`, in their local time — e.g.
  "until Wed Dec 16, 10:33 PM"). Say plainly that the page is temporary.
- **Permanent:** that it does not expire, and that it is unlisted, not
  private — anyone with the link can read it until it is deleted.

Do not claim success on an error; report the `error`.

## 3. Listing, re-signing, taking down

- `publish list [--permanent]` — every object in the mode's bucket
  (`key`, `url`, `size`, `date`). A page shows up as two keys sharing a
  base: `BASE.html` and its source `BASE.md` / `BASE.org`. Temporary
  objects are listed with `s3://` URIs, which are not links.
- `publish sign TARGET [--expires D]` — a fresh signed link to
  something published temporarily (when the user lost the link, or
  wants a shorter one). It is never longer than the object has left.
- `publish delete TARGET` — deletes the page and its source. A URL
  finds its own bucket; a file path needs `--permanent` if that is where
  it was published. **Confirm with the user first**, naming what will
  go — deleting breaks links people may have — then report the keys
  deleted.

`TARGET` is the `file` or `url` that publishing printed (or a `url`
from `list`).

## 0. Is this machine set up?

Just publish. If it fails with an error saying to run `publish check`,
or if the user asks to set up, run `publish check`. It returns `{"ok",
"next", "temporary": {...}, "permanent": {...}}`: do what `next` says,
then check again. Each mode has its own `ok` and `next`; a user who only
wants one mode can leave the other not set up. The steps, in order:

1. **Missing programs** (`missing`): `emacs`, `s3cmd`, `jq`, `git`,
   `curl`. Tell the user what to install. On NixOS they can be used
   without installing via `nix shell nixpkgs#emacs nixpkgs#s3cmd ...`,
   but they must be on `PATH` when the skill runs, so a permanent
   install is better.
2. **`publish install`** clones s3-publish.el (public, over https) into
   `~/git/vendor/enigmacurry/s3-publish.el`. Ask before cloning.
3. **`publish setup ENDPOINT [--permanent]`** adds a profile for a
   bucket, once per mode. Ask the user for the bucket's endpoint, e.g.
   `https://my-scratch.nyc3.digitaloceanspaces.com` (the bucket name is
   its first label; `--bucket` if not; the profile is named after the
   bucket unless `--name`). For the temporary bucket, also its lifetime
   if not 7 days (`--lifetime`). The two modes need **two different
   buckets**.

   The profile is added to the s3-publish settings already in use —
   the user's Emacs custom file, if it has profiles (only the profile
   list is touched), else `~/.config/publish/s3-publish-settings.el`.
   If it went into their Emacs custom file, tell them to restart Emacs
   (or reload that file) before changing s3-publish settings there, or
   Emacs will save over the new profile.
4. **Credentials.** `publish setup-command [--permanent]` prints a
   one-liner. **Do not run it, and never ask the user to paste keys
   into the chat.** Show it to the user and ask them to run it
   themselves by typing `!` followed by the command at the prompt: it
   reads the access key and (without echoing) the secret key, and adds
   them to `~/.authinfo` (mode 600) as `machine s3-publish-PROFILE
   login ... password ...`. If the bucket then rejects them, `check`
   says so: the user must fix that line in `~/.authinfo` themselves.

What must be set on the buckets themselves, by the user:

- **Temporary bucket: a lifecycle rule** deleting objects after its
  lifetime (in s3-publish.el: `M-x s3-publish-bucket-lifecycle`, or
  `s3cmd expire --expiry-days=7 s3://BUCKET`). Without it nothing is
  deleted and only the links expire.
- **Permanent bucket: file listing restricted** (DigitalOcean: the
  Space's Settings > File Listing > Restrict). Otherwise anyone can ask
  the bucket for the list of its pages. `check` tests this
  (`listing_restricted`) and says so when it is open.

The settings file holds each profile's `salt`, which the random URLs
are derived from: never print, publish or commit it.
