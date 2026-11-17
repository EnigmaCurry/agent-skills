---
name: copyparty
description: Copy a file or a folder to a copyparty server over WebDAV (via rclone), and get back its URL. Use when the user asks to upload, copy, send or put files on their copyparty server, or to list what is in a folder there.
allowed-tools: Bash(${CLAUDE_SKILL_DIR}/copyparty:*)
---

Uploads go through the wrapper next to this file, which drives rclone's
WebDAV backend:

- `${CLAUDE_SKILL_DIR}/copyparty` — run it with `--help` for every command

Results come back as JSON on stdout. A failure exits non-zero with
`{"error": "..."}`. rclone's progress goes to stderr.

## 1. Pick the server

Run `copyparty remotes`. Each copyparty server is an rclone `webdav`
remote, and the output lists every one, marking the default.

- **One remote, or a default is set:** use it. Leave out `-r`.
- **Several and no default:** ask the user which one with
  AskUserQuestion. Offer to remember it with `copyparty default NAME`.
- **None:** set one up (next section).

### First-time setup

First ask whether the server needs a login. Some copyparty servers
allow anonymous access, for example one that is only reachable over a
VPN or LAN. For one of those there is no secret to protect, so create
the remote yourself:

```bash
copyparty setup-open NAME URL
```

Otherwise, never ask for the copyparty password in chat, and never put it on a
command line yourself. Ask the user for the server URL and a short
remote name (suggest `copyparty`). The URL can include a volume path,
e.g. `https://files.example.com/inbox/`. Then run:

```bash
copyparty setup-command NAME URL
```

This prints a one-liner that prompts for the password silently and
creates the rclone remote. Tell the user to run it themselves by typing
`!` and pasting the line, then check the remote with `copyparty remotes`.

Copyparty logs in by **password alone**. The username in the remote is
a placeholder (`k`). The exception is a server started with
`--usernames`: then the user must give their real account name. Swap
it in for `user=k` before you hand them the line.

## 2. Copy

```bash
copyparty put SRC [DEST_DIR]            # into DEST_DIR (default: remote root)
copyparty put --as NEWNAME SRC DEST_DIR # under a different name
copyparty put --dry-run SRC DEST_DIR    # show what would be sent
```

- `put` works like `cp SRC DEST_DIR/`. A file lands at
  `DEST_DIR/basename`. A folder lands at `DEST_DIR/basename/` with all
  of its contents, including empty subfolders. Missing folders are
  created.
- It uses `rclone copy`/`copyto`, never `sync`, so **nothing on the
  server is ever deleted**.
- **It will not replace existing files.** If the target name already
  exists, it stops with an error. Tell the user, and re-run with
  `--overwrite` only when they say to replace it. Copying a folder over
  an existing folder merges into it: matching files are updated, other
  files are added, and nothing is removed.
- To pass extra rclone flags, put them after `--`. For example,
  `-- --copy-links` follows symlinks, which rclone skips by default, and
  `-- --exclude '.git/**'` leaves out a folder. For a big or nested
  folder, say what it holds before you send it, and offer exclusions
  for junk like `node_modules`, `.git` or `target/`.

Report the `url` from the output. A folder URL opens copyparty's
browser view of that folder. **The URL alone does not prove anyone else
can open it:** that depends on the volume's permissions. A write-only
(`w`) volume such as a dropbox accepts uploads but shows nothing back.

## 3. Look around

`copyparty ls [PATH]` lists a folder as JSON, with name, dir, size and
modified time. Use it to find a destination or to confirm an upload. If
a listing fails but uploads work, the account probably has write access
without read access there, which is normal for an inbox volume.

## Errors

- **401/403 on put:** the password is wrong, or the account cannot
  write to that volume.
- **403 when overwriting:** replacing a file needs delete (`d`)
  permission on the volume as well as write.
- **Connection refused, or TLS errors:** check the URL with
  `rclone config show NAME`. Don't print the obscured password from it.

Show the user rclone's actual error text rather than paraphrasing it.
