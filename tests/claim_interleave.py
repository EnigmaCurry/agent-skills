#!/usr/bin/env python3
"""Deterministic exhaustive interleaving harness for skills/backlog/backlog.

Drives real `skills/backlog/backlog` subprocesses against an in-process
step-scheduled Forgejo stub server with a virtual server clock (controlling
both comment `created_at` and HTTP `Date` headers).

Verifies Invariants I1-I4 (including mid-flight I4 on every state mutation)
and valid final state across:
  1. 2 racers exhaustively (distinct names): all C(8,4)=70 orderings + split-R2
  2. 2 racers exhaustively (same BACKLOG_AGENT name): all C(8,4)=70 orderings
  3. 3 racers exhaustively (canonical up to symmetry): all 280 orderings +
     24 delayed-label W1 splits + 6 comma/unicode/same-name 3-racer orderings
  4. Third party doing release / block / done at every step boundary:
     against 1 racer (21) and 2 racers (27), plus release + same-name reclaim
     during Step 4->6 (3)
  5. Stalling racer (> half_stale and > STALE_SEC) at every step boundary:
     1 racer alone (10) and 2 racers distinct & same-name (20)
  6. Racer killed (SIGKILL) at every step boundary + follow-up claim/release (10)
  7. Comment DELETE returning HTTP 403 (10)
  8. Unprewarmed claimant labels (verifies losers never POST /labels) (4)
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import combinations
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlparse


BASE_TIME = 1797600000  # 2026-12-18T13:20:00Z
CLAIMANT_DESC = "claimant"
REPO = "alice/demo"
ISSUE_NUM = 1
STEP_TIMEOUT = 20.0


def iso_ts(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def gen_2_actor_orderings(k_a: int, k_b: int):
    """All C(k_a + k_b, k_a) interleavings of k_a 'A' steps and k_b 'B' steps."""
    total = k_a + k_b
    for a_positions in combinations(range(total), k_a):
        aset = set(a_positions)
        yield tuple("A" if i in aset else "B" for i in range(total))


def gen_3_actor_canonical_orderings(k: int):
    """All canonical interleavings of 3 symmetric actors (k steps each).

    Canonical symmetry breaking: first occurrence of 'A' precedes 'B',
    which precedes 'C'. Produces (3k)! / ((k!)^3 * 3!) unique orderings.
    For k=3 this yields all 280 canonical 3-racer interleavings.
    """
    out = []
    cur = []

    def rec(ra, rb, rc, seen_b, seen_c):
        if ra == 0 and rb == 0 and rc == 0:
            out.append(tuple(cur))
            return
        if ra > 0:
            cur.append("A")
            rec(ra - 1, rb, rc, seen_b, seen_c)
            cur.pop()
        if rb > 0 and ra < k:
            cur.append("B")
            rec(ra, rb - 1, rc, True, seen_c)
            cur.pop()
        if rc > 0 and seen_b:
            cur.append("C")
            rec(ra, rb, rc - 1, seen_b, True)
            cur.pop()

    rec(k, k, k, False, False)
    return out


class StepStubServer:
    """Single-scenario Forgejo HTTP stub with deterministic per-actor stepping."""

    def __init__(
        self,
        actor_tokens: dict,
        prewarm_claimants: list,
        delete_comment_403: bool = False,
        initial_labels: list = None,
        initial_comments: list = None,
    ):
        self.actor_tokens = actor_tokens  # token -> actor_id
        self.delete_comment_403 = delete_comment_403
        self.lock = threading.Lock()
        self.cv = threading.Condition(self.lock)

        self.sim_time = BASE_TIME
        self.next_label_id = 1
        self.next_comment_id = 100
        self.labels = {}  # id -> dict
        self.label_by_name = {}  # name -> id

        for nm, col, desc in [
            ("P1", "#d73a4a", ""),
            ("P2", "#fbca04", ""),
            ("P3", "#c5def5", ""),
            ("in hand", "#0e8a16", ""),
            ("blocked", "#b60205", ""),
            ("idea", "#5319e7", ""),
            ("dropped", "#6a737d", ""),
        ]:
            self._add_repo_label(nm, col, desc)
        for nm in prewarm_claimants:
            if nm not in self.label_by_name:
                self._add_repo_label(nm, "#1d76db", CLAIMANT_DESC)

        init_lbls = [self.label_by_name["P2"]]
        for nm in (initial_labels or []):
            if nm not in self.label_by_name:
                self._add_repo_label(nm, "#1d76db", CLAIMANT_DESC)
            if self.label_by_name[nm] not in init_lbls:
                init_lbls.append(self.label_by_name[nm])

        self.issue = {
            "number": ISSUE_NUM,
            "title": "Interleave task",
            "body": "Body text",
            "state": "open",
            "label_ids": init_lbls,
            "user": {"login": "alice"},
            "created_at": iso_ts(self.sim_time),
            "updated_at": iso_ts(self.sim_time),
            "closed_at": None,
            "html_url": f"http://127.0.0.1/{REPO}/issues/{ISSUE_NUM}",
            "pull_request": None,
        }
        self.comments = []
        for ic in (initial_comments or []):
            cid = self.next_comment_id
            self.next_comment_id += 1
            self.comments.append(
                {
                    "id": cid,
                    "body": ic["body"],
                    "user": {"login": "alice"},
                    "created_at": iso_ts(self.sim_time - ic.get("age_sec", 0)),
                }
            )

        # Scheduling state per actor
        self.free_run = False
        self.free_actors = set()
        self.waiting = {}  # actor -> {"op": str, "allow": Event, "done": Event}

        # Audit logs
        self.trace = []  # list of (actor, method, path, status, sim_time, labels_after)
        self.midflight_i4_violations = []
        self.actor_stats = {}

        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def date_time_string(self, timestamp=None):
                with server_ref.lock:
                    t = server_ref.sim_time
                return formatdate(t, usegmt=True)

            def _send(self, code, obj=None):
                if obj is None:
                    raw = b""
                else:
                    raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                if raw:
                    self.wfile.write(raw)

            def _actor(self):
                auth = self.headers.get("Authorization", "")
                if auth.startswith("token "):
                    tok = auth[6:].strip()
                    return server_ref.actor_tokens.get(tok, "UNKNOWN")
                return "UNKNOWN"

            def _read_body(self):
                ln = int(self.headers.get("Content-Length", "0"))
                if ln <= 0:
                    return {}
                raw = self.rfile.read(ln)
                return json.loads(raw.decode("utf-8"))

            def _handle(self, method):
                actor = self._actor()
                parsed = urlparse(self.path)
                path = parsed.path
                body = self._read_body() if method in ("POST", "PATCH", "PUT") else {}

                # Classify controlled vs pass-through
                controlled_op = server_ref._classify_op(method, path)
                gate = None
                if controlled_op is not None:
                    with server_ref.cv:
                        if not server_ref.free_run and actor not in server_ref.free_actors:
                            gate = {
                                "op": controlled_op,
                                "allow": threading.Event(),
                                "done": threading.Event(),
                            }
                            server_ref.waiting[actor] = gate
                            server_ref.cv.notify_all()
                    if gate is not None:
                        gate["allow"].wait(timeout=STEP_TIMEOUT)

                code, resp = server_ref._execute(actor, method, path, body)
                try:
                    self._send(code, resp)
                except BrokenPipeError:
                    pass
                finally:
                    if gate is not None:
                        with server_ref.cv:
                            if server_ref.waiting.get(actor) is gate:
                                del server_ref.waiting[actor]
                            gate["done"].set()
                            server_ref.cv.notify_all()

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def do_PATCH(self):
                self._handle("PATCH")

            def do_DELETE(self):
                self._handle("DELETE")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        self.thread.start()

    def _add_repo_label(self, name, color, desc):
        lid = self.next_label_id
        self.next_label_id += 1
        self.labels[lid] = {"id": lid, "name": name, "color": color, "description": desc}
        self.label_by_name[name] = lid
        return self.labels[lid]

    def _stats(self, actor):
        st = self.actor_stats.get(actor)
        if st is None:
            st = {
                "repo_label_creates": 0,
                "label_posts": [],
                "label_deletes": [],
                "comment_posts": [],
                "comment_deletes": [],
                "saw_reread_comments": False,
                "label_post_before_reread": False,
            }
            self.actor_stats[actor] = st
        return st

    def _classify_op(self, method, path):
        prefix = f"/api/v1/repos/{REPO}"
        if not path.startswith(prefix):
            return None
        sub = path[len(prefix):]
        if sub == "/labels":
            return None  # pass-through (still audited in _execute!)
        if sub == f"/issues/{ISSUE_NUM}":
            return f"{method}:issue"
        if sub == f"/issues/{ISSUE_NUM}/comments":
            return f"{method}:comments"
        if sub == f"/issues/{ISSUE_NUM}/labels":
            return f"{method}:issue_labels"
        if re.match(rf"^/issues/{ISSUE_NUM}/labels/\d+$", sub):
            return f"{method}:issue_label_del"
        if re.match(r"^/issues/comments/\d+$", sub):
            return f"{method}:comment_del"
        return None

    def _issue_obj_locked(self):
        lbls = [self.labels[lid] for lid in self.issue["label_ids"] if lid in self.labels]
        return {
            "number": self.issue["number"],
            "title": self.issue["title"],
            "body": self.issue["body"],
            "state": self.issue["state"],
            "labels": lbls,
            "comments": len(self.comments),
            "user": self.issue["user"],
            "created_at": self.issue["created_at"],
            "updated_at": self.issue["updated_at"],
            "closed_at": self.issue["closed_at"],
            "html_url": self.issue["html_url"],
            "pull_request": None,
        }

    def _check_i4_locked(self, actor, op):
        lbls = [self.labels[lid] for lid in self.issue["label_ids"] if lid in self.labels]
        has_ih = any(l["name"] == "in hand" for l in lbls)
        claimants = [l["name"] for l in lbls if l["description"] == CLAIMANT_DESC]
        if has_ih and len(claimants) == 0:
            self.midflight_i4_violations.append(
                f"I4 mid-flight violation after {actor} {op}: labels={[l['name'] for l in lbls]}"
            )

    def _execute(self, actor, method, path, body):
        prefix = f"/api/v1/repos/{REPO}"
        sub = path[len(prefix):] if path.startswith(prefix) else path
        with self.lock:
            st = self._stats(actor)
            code, resp = 404, {"message": "not found"}

            if method == "GET" and sub == "/labels":
                code, resp = 200, list(self.labels.values())

            elif method == "POST" and sub == "/labels":
                nm = body.get("name", "")
                if nm in self.label_by_name:
                    code, resp = 201, self.labels[self.label_by_name[nm]]
                else:
                    st["repo_label_creates"] += 1
                    lbl = self._add_repo_label(nm, body.get("color", "#ededed"), body.get("description", ""))
                    code, resp = 201, lbl

            elif method == "GET" and sub == f"/issues/{ISSUE_NUM}":
                code, resp = 200, self._issue_obj_locked()

            elif method == "PATCH" and sub == f"/issues/{ISSUE_NUM}":
                if "state" in body:
                    self.issue["state"] = body["state"]
                    if body["state"] == "closed":
                        self.issue["closed_at"] = iso_ts(self.sim_time)
                    else:
                        self.issue["closed_at"] = None
                self.issue["updated_at"] = iso_ts(self.sim_time)
                self._check_i4_locked(actor, f"PATCH {sub}")
                code, resp = 200, self._issue_obj_locked()

            elif method == "GET" and sub == f"/issues/{ISSUE_NUM}/comments":
                if len(st["comment_posts"]) > 0:
                    st["saw_reread_comments"] = True
                code, resp = 200, list(self.comments)

            elif method == "POST" and sub == f"/issues/{ISSUE_NUM}/comments":
                cid = self.next_comment_id
                self.next_comment_id += 1
                cm = {
                    "id": cid,
                    "body": body.get("body", ""),
                    "user": {"login": "alice"},
                    "created_at": iso_ts(self.sim_time),
                }
                self.comments.append(cm)
                st["comment_posts"].append(cid)
                code, resp = 201, cm

            elif method == "DELETE" and re.match(r"^/issues/comments/(\d+)$", sub):
                cid = int(sub.rsplit("/", 1)[1])
                st["comment_deletes"].append(cid)
                if self.delete_comment_403:
                    code, resp = 403, {"message": "forbidden by test"}
                else:
                    before = len(self.comments)
                    self.comments = [c for c in self.comments if c["id"] != cid]
                    code, resp = (204, None) if len(self.comments) < before else (404, {"message": "not found"})

            elif method == "POST" and sub == f"/issues/{ISSUE_NUM}/labels":
                if not st["saw_reread_comments"] and actor != "3P":
                    st["label_post_before_reread"] = True
                added_names = []
                for lid in body.get("labels", []):
                    if lid in self.labels:
                        if lid not in self.issue["label_ids"]:
                            self.issue["label_ids"].append(lid)
                        added_names.append(self.labels[lid]["name"])
                st["label_posts"].append(added_names)
                self._check_i4_locked(actor, f"POST {sub} {added_names}")
                code, resp = 200, [self.labels[l] for l in self.issue["label_ids"] if l in self.labels]

            elif method == "DELETE" and re.match(rf"^/issues/{ISSUE_NUM}/labels/(\d+)$", sub):
                lid = int(sub.rsplit("/", 1)[1])
                lname = self.labels[lid]["name"] if lid in self.labels else f"#{lid}"
                st["label_deletes"].append(lname)
                if lid in self.issue["label_ids"]:
                    self.issue["label_ids"].remove(lid)
                    code, resp = 204, None
                else:
                    code, resp = 404, {"message": "not found"}
                self._check_i4_locked(actor, f"DELETE {sub} ({lname})")

            lbl_names = [self.labels[l]["name"] for l in self.issue["label_ids"] if l in self.labels]
            self.trace.append((actor, method, sub, code, self.sim_time, list(lbl_names)))
            return code, resp

    def advance_time(self, seconds: int):
        with self.lock:
            self.sim_time += seconds

    def step_actor(self, actor: str, proc: subprocess.Popen):
        """Wait until actor hits a controlled request or exits; release that request."""
        deadline = time.monotonic() + STEP_TIMEOUT
        gate = None
        with self.cv:
            while True:
                if actor in self.waiting:
                    gate = self.waiting[actor]
                    break
                if proc.poll() is not None:
                    return "EXITED"
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError(f"Actor {actor} timed out waiting for next step; trace={self.trace}")
                self.cv.wait(timeout=min(0.02, rem))
        op = gate["op"]
        gate["allow"].set()
        if not gate["done"].wait(timeout=STEP_TIMEOUT):
            raise TimeoutError(f"Actor {actor} timed out completing {op}; trace={self.trace}")
        return op

    def release_actor_free(self, actor: str):
        with self.cv:
            self.free_actors.add(actor)
            if actor in self.waiting:
                self.waiting[actor]["allow"].set()
            self.cv.notify_all()

    def release_all_free(self):
        with self.cv:
            self.free_run = True
            for g in list(self.waiting.values()):
                g["allow"].set()
            self.cv.notify_all()

    def snapshot(self):
        with self.lock:
            lbls = [self.labels[l] for l in self.issue["label_ids"] if l in self.labels]
            return {
                "state": self.issue["state"],
                "labels": [l["name"] for l in lbls],
                "claimants": [l["name"] for l in lbls if l["description"] == CLAIMANT_DESC],
                "has_in_hand": any(l["name"] == "in hand" for l in lbls),
                "has_blocked": any(l["name"] == "blocked" for l in lbls),
                "comments": list(self.comments),
                "i4_violations": list(self.midflight_i4_violations),
                "actor_stats": {k: dict(v) for k, v in self.actor_stats.items()},
                "trace": list(self.trace),
            }

    def close(self):
        self.release_all_free()
        self.httpd.shutdown()
        self.httpd.server_close()


def spawn_backlog(
    backlog_script: str,
    base_url: str,
    token_file: str,
    runtime_dir: str,
    agent_name: str,
    cmd_args: list,
    stale_sec: int = 30,
):
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": runtime_dir,
        "TMPDIR": runtime_dir,
        "XDG_RUNTIME_DIR": runtime_dir,
        "LC_ALL": "C",
        "LANG": "C",
        "BACKLOG_FORGEJO_URL": base_url,
        "BACKLOG_FORGEJO_REPO": REPO,
        "BACKLOG_FORGEJO_TOKEN_FILE": token_file,
        "BACKLOG_AGENT": agent_name,
        "BACKLOG_ALLOW_HTTP": "1",
        "BACKLOG_CLAIM_SETTLE": "0",
        "BACKLOG_CLAIM_STALE_SEC": str(stale_sec),
    }
    return subprocess.Popen(
        ["bash", backlog_script] + cmd_args,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def run_scenario(backlog_script: str, work_root: str, spec: dict):
    """Execute one deterministic interleaving scenario and assert I1-I4 + final state."""
    name = spec["name"]
    racers = spec["racers"]  # list of (actor_id, agent_name)
    schedule = spec["schedule"]  # list of step items
    prewarm = spec.get("prewarm", True)
    delete_403 = spec.get("delete_403", False)
    stale_sec = spec.get("stale_sec", 30)
    expect_max_winners = spec.get("max_winners", 1)
    expect_final = spec.get("expect_final", "claim_or_clean")
    third_party_op = spec.get("third_party_op", None)  # ("release"|"block"|"done")
    initial_comments = spec.get("initial_comments", None)
    initial_labels = spec.get("initial_labels", None)

    sdir = tempfile.mkdtemp(prefix="sc-", dir=work_root)
    try:
        actor_tokens = {}
        token_files = {}
        rt_dirs = {}
        all_actors = [aid for aid, _ in racers] + ["3P", "FUP"]
        for idx, aid in enumerate(all_actors):
            tok = f"tok-{aid}-{idx:03d}"
            actor_tokens[tok] = aid
            tf = os.path.join(sdir, f"tok-{aid}")
            with open(tf, "w") as f:
                f.write(tok + "\n")
            os.chmod(tf, 0o600)
            token_files[aid] = tf
            rd = os.path.join(sdir, f"rt-{aid}")
            os.makedirs(rd, mode=0o700)
            rt_dirs[aid] = rd

        prewarm_names = list({ag for _, ag in racers}) if prewarm else []
        if spec.get("followup_agent"):
            prewarm_names.append(spec["followup_agent"])

        srv = StepStubServer(
            actor_tokens=actor_tokens,
            prewarm_claimants=prewarm_names,
            delete_comment_403=delete_403,
            initial_labels=initial_labels,
            initial_comments=initial_comments,
        )
        base_url = f"http://127.0.0.1:{srv.port}"
        procs = {}
        agent_of = {}
        killed = set()

        try:
            for aid, ag in racers:
                agent_of[aid] = ag
                procs[aid] = spawn_backlog(
                    backlog_script, base_url, token_files[aid], rt_dirs[aid], ag,
                    ["claim", str(ISSUE_NUM)], stale_sec=stale_sec
                )

            def do_actor_phase(aid: str, split_r2: bool = False):
                if aid in killed:
                    return
                op = srv.step_actor(aid, procs[aid])
                if not split_r2 and op == "GET:issue":
                    # Check if this is Step 3/Step 6 (already posted comment): pair with GET:comments
                    st = srv.actor_stats.get(aid, {})
                    if len(st.get("comment_posts", [])) > 0:
                        srv.step_actor(aid, procs[aid])

            for step in schedule:
                if isinstance(step, str):
                    do_actor_phase(step, split_r2=False)
                elif isinstance(step, tuple):
                    kind = step[0]
                    if kind == "RAW":
                        do_actor_phase(step[1], split_r2=True)
                    elif kind == "ADVANCE":
                        srv.advance_time(step[1])
                    elif kind == "KILL":
                        aid = step[1]
                        killed.add(aid)
                        procs[aid].kill()
                        procs[aid].wait(timeout=5)
                        srv.release_actor_free(aid)
                    elif kind == "3P":
                        op3 = step[1]
                        srv.release_actor_free("3P")
                        if op3 == "release":
                            args3 = ["release", str(ISSUE_NUM)]
                        elif op3 == "block":
                            args3 = ["block", str(ISSUE_NUM), "blocked by 3p"]
                        elif op3 == "done":
                            args3 = ["done", str(ISSUE_NUM), "done by 3p"]
                        else:
                            raise ValueError(f"unknown 3P op: {op3}")
                        p3 = spawn_backlog(
                            backlog_script, base_url, token_files["3P"], rt_dirs["3P"], "third-party",
                            args3, stale_sec=stale_sec
                        )
                        p3.communicate(timeout=STEP_TIMEOUT)
                    elif kind == "SPAWN_FUP":
                        fup_ag = step[1]
                        fup_args = step[2]
                        srv.release_actor_free("FUP")
                        agent_of["FUP"] = fup_ag
                        p_fup = spawn_backlog(
                            backlog_script, base_url, token_files["FUP"], rt_dirs["FUP"], fup_ag,
                            fup_args, stale_sec=stale_sec
                        )
                        procs["FUP"] = p_fup
                        p_fup.wait(timeout=STEP_TIMEOUT)
                    elif kind == "DRAIN_ACTOR":
                        aid = step[1]
                        srv.release_actor_free(aid)
                        procs[aid].wait(timeout=STEP_TIMEOUT)

            # Drain all remaining actors cleanly
            srv.release_all_free()
            rcs = {}
            errs = {}
            for aid, p in procs.items():
                if aid in killed:
                    rcs[aid] = -9
                    errs[aid] = "(killed)"
                else:
                    out, err = p.communicate(timeout=STEP_TIMEOUT)
                    rcs[aid] = p.returncode
                    errs[aid] = err.strip()

            snap = srv.snapshot()
            failures = []

            # Collect racing actors (exclude killed from winner count, check exit codes)
            live_racers = [aid for aid in procs if aid not in killed and aid != "3P"]
            winners = [aid for aid in live_racers if rcs[aid] == 0]
            losers = [aid for aid in live_racers if rcs[aid] != 0]

            # All non-killed racers must exit 0 (win), 7 (conflict/backoff), or 1 if
            # a third party already blocked/closed the issue before this racer's Step 1.
            for aid in live_racers:
                if rcs[aid] in (0, 7):
                    continue
                if (
                    rcs[aid] == 1
                    and third_party_op in ("block", "done")
                    and ("is blocked" in errs[aid] or "is closed" in errs[aid])
                    and len(snap["actor_stats"].get(aid, {}).get("comment_posts", [])) == 0
                    and len(snap["actor_stats"].get(aid, {}).get("label_posts", [])) == 0
                ):
                    continue
                failures.append(f"unexpected rc={rcs[aid]} for {aid} (stderr={errs[aid]!r})")

            # I1: At most expect_max_winners exit 0
            if len(winners) > expect_max_winners:
                failures.append(f"I1 violated: {len(winners)} winners ({winners}) > {expect_max_winners}")

            # I4: Never in hand with 0 claimants (mid-flight OR final)
            if snap["i4_violations"]:
                failures.extend(snap["i4_violations"])
            if snap["has_in_hand"] and len(snap["claimants"]) == 0:
                failures.append(f"I4 final violation: in hand with 0 claimants (labels={snap['labels']})")

            # I2 & I3 checks per actor
            winner_names = {agent_of[w] for w in winners}
            for aid in live_racers:
                ast = snap["actor_stats"].get(aid, {})
                # I3: Never POST /issues/N/labels before completing Step 3 GET /comments
                if ast.get("label_post_before_reread"):
                    failures.append(f"I3 violated: {aid} posted labels before Step 3 re-read")
                # I2: Never delete another actor's comment
                own_cids = set(ast.get("comment_posts", []))
                for dcid in ast.get("comment_deletes", []):
                    if dcid not in own_cids:
                        failures.append(f"I2 violated: {aid} deleted foreign comment {dcid} (own={own_cids})")
                # I3: Loser that never entered Step 6 (never POSTed issue labels) must touch 0 labels
                if aid in losers:
                    if len(ast.get("label_posts", [])) == 0:
                        if ast.get("repo_label_creates", 0) > 0:
                            failures.append(f"I2/I3 violated: loser {aid} created repo labels")
                        if len(ast.get("label_deletes", [])) > 0:
                            failures.append(f"I3 violated: Step-4 loser {aid} deleted labels {ast['label_deletes']}")
                    # Loser must not leave its own unique claimant label behind
                    # (except under J2 when a newer-epoch claim already existed on Step-6 re-read,
                    # in which case J2 requires the aborting process to touch ZERO labels).
                    if expect_final != "j2_newer_epoch_preserved":
                        if agent_of[aid] not in winner_names and agent_of[aid] in snap["claimants"]:
                            failures.append(
                                f"I2 violated: loser {aid} ({agent_of[aid]}) left label on issue ({snap['claimants']})"
                            )
                    else:
                        if len(ast.get("label_deletes", [])) > 0:
                            failures.append(
                                f"J2 violated: loser {aid} deleted labels despite newer-epoch claim: {ast['label_deletes']}"
                            )

            # Final state check
            if expect_final == "claim_or_clean":
                if len(winners) == 1 and third_party_op is None:
                    wname = agent_of[winners[0]]
                    if snap["state"] != "open" or not snap["has_in_hand"] or snap["claimants"] != [wname]:
                        failures.append(
                            f"final state mismatch for winner {winners[0]} ({wname}): "
                            f"state={snap['state']} labels={snap['labels']}"
                        )
                elif len(winners) == 0 and third_party_op is None:
                    # Unclaimed & not in hand (unless a killed actor died AFTER Step 6 POST labels!)
                    if not killed:
                        if snap["state"] != "open" or snap["has_in_hand"] or len(snap["claimants"]) != 0:
                            failures.append(
                                f"final state mismatch (0 winners): state={snap['state']} labels={snap['labels']}"
                            )
                # General valid final state invariant for EVERY ordering (including 3P & kills):
                valid_final = (
                    (snap["state"] == "open" and snap["has_in_hand"] and len(snap["claimants"]) == 1 and not snap["has_blocked"])
                    or (snap["state"] == "open" and not snap["has_in_hand"] and len(snap["claimants"]) == 0)
                    or (snap["state"] == "closed" and not snap["has_in_hand"] and len(snap["claimants"]) == 0)
                )
                if not valid_final:
                    failures.append(f"invalid final state: state={snap['state']} labels={snap['labels']}")

            if expect_final == "exact_one_winner":
                if len(winners) != 1:
                    failures.append(f"expected exactly 1 winner, got {len(winners)} (rcs={rcs})")
                else:
                    wname = agent_of[winners[0]]
                    if snap["state"] != "open" or not snap["has_in_hand"] or snap["claimants"] != [wname]:
                        failures.append(f"expected backed claim by {wname}, got labels={snap['labels']}")

            if expect_final == "j2_newer_epoch_preserved":
                if len(winners) != 1:
                    failures.append(f"expected exactly 1 winner, got {len(winners)} (rcs={rcs})")
                else:
                    wname = agent_of[winners[0]]
                    if snap["state"] != "open" or not snap["has_in_hand"] or wname not in snap["claimants"]:
                        failures.append(f"J2 newer-epoch winner {wname} not preserved: labels={snap['labels']}")

            if expect_final == "zero_winners_clean":
                if len(winners) != 0:
                    failures.append(f"expected 0 winners, got {winners} (rcs={rcs})")
                if snap["has_in_hand"] or len(snap["claimants"]) != 0:
                    failures.append(f"expected clean unclaimed state, got labels={snap['labels']}")

            if expect_final == "blocked_clean":
                if not snap["has_blocked"] or snap["has_in_hand"] or len(snap["claimants"]) != 0:
                    failures.append(f"expected blocked clean state, got state={snap['state']} labels={snap['labels']}")

            if expect_final == "closed_clean":
                if snap["state"] != "closed" or snap["has_in_hand"] or len(snap["claimants"]) != 0:
                    failures.append(f"expected closed clean state, got state={snap['state']} labels={snap['labels']}")

            if failures:
                return (name, False, "; ".join(failures) + f" | rcs={rcs} | trace={snap['trace']}")
            return (name, True, "")
        finally:
            for p in procs.values():
                if p.poll() is None:
                    p.kill()
                    try:
                        p.wait(timeout=2)
                    except Exception:
                        pass
            srv.close()
    finally:
        shutil.rmtree(sdir, ignore_errors=True)


def build_scenarios():
    scenarios = []

    # 1. Exhaustive 2 racers (distinct names): all C(8,4) = 70 orderings + 4 split-R2 orderings
    for idx, seq in enumerate(gen_2_actor_orderings(4, 4)):
        scenarios.append({
            "name": f"2r_distinct_{idx:02d}",
            "racers": [("A", "alice"), ("B", "bob")],
            "schedule": list(seq),
            "expect_final": "exact_one_winner",
        })
    # Explicit split-R2 orderings (GET:issue separated from GET:comments)
    for idx, sched in enumerate([
        # B does GET:issue before A posts labels, then GET:comments after A posts labels
        [("RAW", "A"), ("RAW", "B"), ("RAW", "A"), ("RAW", "B"), ("RAW", "A"), ("RAW", "A"),
         ("RAW", "B"), ("RAW", "A"), ("RAW", "B")],
        # A does GET:issue, B posts comment, A does GET:comments
        [("RAW", "A"), ("RAW", "A"), ("RAW", "A"), ("RAW", "B"), ("RAW", "B"), ("RAW", "A")],
        # Comma/quotes/unicode claimant racing with normal claimant
        ["A", "B", "A", "B", "A", "B", "A", "B"],
        ["B", "A", "B", "A", "B", "A", "B", "A"],
    ]):
        ag_b = 'Smith, "Alice" 日本語' if idx >= 2 else "bob"
        scenarios.append({
            "name": f"2r_split_or_unicode_{idx:02d}",
            "racers": [("A", "alice"), ("B", ag_b)],
            "schedule": sched,
            "expect_final": "exact_one_winner",
        })

    # 2. Exhaustive 2 racers with the SAME BACKLOG_AGENT name: all C(8,4) = 70 orderings
    for idx, seq in enumerate(gen_2_actor_orderings(4, 4)):
        scenarios.append({
            "name": f"2r_same_name_{idx:02d}",
            "racers": [("A", "same-bot"), ("B", "same-bot")],
            "schedule": list(seq),
            "expect_final": "exact_one_winner",
        })

    # 3. Exhaustive 3 racers (canonical): all 280 orderings + 24 delayed-W1 splits + 6 same-name/mixed
    for idx, seq in enumerate(gen_3_actor_canonical_orderings(3)):
        scenarios.append({
            "name": f"3r_canonical_{idx:03d}",
            "racers": [("A", "alice"), ("B", "bob"), ("C", "carol")],
            "schedule": list(seq),
            "expect_final": "exact_one_winner",
        })
    # 24 delayed-W1 3-racer orderings (all 6 permutations of comment order x 4 W1 delay points)
    perms3 = [
        ("A", "B", "C"), ("A", "C", "B"), ("B", "A", "C"),
        ("B", "C", "A"), ("C", "A", "B"), ("C", "B", "A"),
    ]
    for pidx, (x, y, z) in enumerate(perms3):
        # Everyone reads R1, posts P1 in order (x, y, z), then x finishes R2 and stalls before W1
        base = [x, y, z, x, y, z]
        for vidx, tail in enumerate([
            [x, y, z, y, z, x],
            [y, z, x, y, z, x],
            [y, y, z, z, x, x],
            [z, y, x, z, y, x],
        ]):
            scenarios.append({
                "name": f"3r_delayed_w1_{pidx}_{vidx}",
                "racers": [("A", "alice"), ("B", "bob"), ("C", "carol")],
                "schedule": base + tail,
                "expect_final": "exact_one_winner",
            })
    # 6 same-name 3-racer interleavings (all three share identical BACKLOG_AGENT!)
    for idx, tail in enumerate([
        ["A", "B", "C", "A", "B", "C", "A", "B", "C", "A", "B", "C"],
        ["A", "B", "C", "B", "C", "A", "C", "A", "B", "A", "B", "C"],
        ["A", "B", "C", "C", "B", "A", "A", "B", "C", "C", "B", "A"],
        ["A", "A", "B", "B", "C", "C", "A", "B", "C", "A", "B", "C"],
        ["A", "B", "A", "B", "C", "C", "B", "C", "A", "A", "B", "C"],
        ["A", "B", "C", "A", "A", "B", "C", "B", "C", "A"],
    ]):
        scenarios.append({
            "name": f"3r_same_name_{idx:02d}",
            "racers": [("A", "same-bot"), ("B", "same-bot"), ("C", "same-bot")],
            "schedule": tail,
            "expect_final": "exact_one_winner",
        })

    # 4. Third party doing release / block / done at EVERY possible step boundary
    # 4a: 1 racer (6 raw steps: R1, P1, R2i, R2c, W1, W2) -> 7 insertion points x 3 ops = 21
    raw_1r = [("RAW", "A")] * 6
    for op3 in ("release", "block", "done"):
        for pos in range(7):
            sched = raw_1r[:pos] + [("3P", op3)] + raw_1r[pos:]
            exp = "claim_or_clean"
            if op3 == "block" and pos >= 1:
                exp = "blocked_clean"
            elif op3 == "done" and pos >= 1:
                exp = "closed_clean"
            scenarios.append({
                "name": f"3p_1r_{op3}_at_{pos}",
                "racers": [("A", "alice")],
                "schedule": sched,
                "third_party_op": op3,
                "expect_final": exp,
            })

    # 4b: 2 racers (8 steps: R1, R1, P1, P1, R2, R2, W1, W1) -> 9 insertion points x 3 ops = 27
    base_2r = ["A", "B", "A", "B", "A", "B", "A", "B"]
    for op3 in ("release", "block", "done"):
        for pos in range(9):
            sched = base_2r[:pos] + [("3P", op3)] + base_2r[pos:]
            exp = "claim_or_clean"
            if op3 == "block" and pos >= 2:
                exp = "blocked_clean"
            elif op3 == "done" and pos >= 2:
                exp = "closed_clean"
            scenarios.append({
                "name": f"3p_2r_{op3}_at_{pos}",
                "racers": [("A", "alice"), ("B", "bob")],
                "schedule": sched,
                "third_party_op": op3,
                "expect_final": exp,
            })

    # 4c: Release + new-epoch reclaim (same name AND different name) while old A is paused Step 4->6 (3)
    for idx, (fup_ag, pause_before_w1) in enumerate([
        ("same-bot", True),   # A finishes R2 -> 3P release -> FUP (same-bot!) claims -> A runs W1+W2 and aborts cleanly!
        ("bob", True),        # A finishes R2 -> 3P release -> FUP (bob) claims -> A runs W1+W2 and aborts cleanly!
        ("same-bot", False),  # A runs W1 -> 3P release -> FUP (same-bot!) claims -> A runs W2 and aborts cleanly!
    ]):
        if pause_before_w1:
            sched = ["A", "A", "A", ("3P", "release"), ("SPAWN_FUP", fup_ag, ["claim", str(ISSUE_NUM)]), "A", "A"]
        else:
            sched = ["A", "A", "A", "A", ("3P", "release"), ("SPAWN_FUP", fup_ag, ["claim", str(ISSUE_NUM)]), "A"]
        scenarios.append({
            "name": f"3p_release_reclaim_{idx:02d}",
            "racers": [("A", "same-bot")],
            "followup_agent": fup_ag,
            "schedule": sched,
            "third_party_op": "release",
            "max_winners": 1,  # A MUST exit 7, FUP MUST exit 0 -> exactly 1 winner!
            "expect_final": "j2_newer_epoch_preserved" if idx == 1 else "exact_one_winner",
        })

    # 5. Stalling racer (> half_stale=+16s AND > STALE_SEC=+35s) at EACH step boundary
    # 5a: 1 racer alone at 5 points x 2 durations = 10
    for dur_lbl, delta in [("half", 16), ("full", 35)]:
        for pos in range(5):
            # Steps of 1 racer: 0=before R1, 1=after R1, 2=after P1 (Step 2->3), 3=after R2 (Step 4->6), 4=after W1 (Step 6 POST->W2)
            base = ["A", "A", "A", "A", "A"]
            sched = base[:pos] + [("ADVANCE", delta)] + base[pos:]
            # Stall before P1 (pos 0 or 1) happens before comment is created -> age is still 0 -> wins!
            # Stall after P1 (pos 2, 3, or 4) -> age > half_stale -> loses cleanly (0 winners, unclaimed)!
            exp = "exact_one_winner" if pos < 2 else "zero_winners_clean"
            scenarios.append({
                "name": f"stall_1r_{dur_lbl}_at_{pos}",
                "racers": [("A", "alice")],
                "schedule": sched,
                "expect_final": exp,
            })

    # 5b: 2 racers where A stalls (+16s or +35s) at each of 5 steps while B runs to completion
    # Both distinct names and SAME name -> 5 x 2 x 2 = 20
    for mode_lbl, ag_a, ag_b in [("distinct", "alice", "bob"), ("same", "same-bot", "same-bot")]:
        for dur_lbl, delta in [("half", 16), ("full", 35)]:
            for pos in range(5):
                # A executes `pos` steps, then time advances by `delta`, then B runs completely, then A resumes!
                sched = ["A"] * pos + [("ADVANCE", delta), ("DRAIN_ACTOR", "B")] + ["A"] * (6 - pos)
                scenarios.append({
                    "name": f"stall_2r_{mode_lbl}_{dur_lbl}_at_{pos}",
                    "racers": [("A", ag_a), ("B", ag_b)],
                    "schedule": sched,
                    "expect_final": "claim_or_clean",
                })

    # 6. Racer killed (SIGKILL) at EACH step + follow-up racer B (before/after stale OR release) = 10
    for pos in range(5):
        # 6a: Kill A after `pos` steps, advance +35s (stale), then B claims
        sched_stale = ["A"] * (pos + 1) + [("KILL", "A"), ("ADVANCE", 35), ("SPAWN_FUP", "bob", ["claim", str(ISSUE_NUM)])]
        scenarios.append({
            "name": f"kill_at_{pos}_then_stale_b",
            "racers": [("A", "alice")],
            "followup_agent": "bob",
            "schedule": sched_stale,
            "expect_final": "claim_or_clean",
        })
        # 6b: Kill A after `pos` steps, NO advance (fresh), then B claims (or release if killed after W1)
        sched_fresh = ["A"] * (pos + 1) + [("KILL", "A"), ("SPAWN_FUP", "bob", ["claim", str(ISSUE_NUM)])]
        scenarios.append({
            "name": f"kill_at_{pos}_then_fresh_b",
            "racers": [("A", "alice")],
            "followup_agent": "bob",
            "schedule": sched_fresh,
            "expect_final": "claim_or_clean",
        })

    # 7. Comment DELETE returning HTTP 403 (10 orderings)
    for idx, (rlist, sched, exp) in enumerate([
        ([("A", "alice"), ("B", "bob")], ["A", "B", "A", "B", "A", "B", "A", "B"], "exact_one_winner"),
        ([("A", "alice"), ("B", "bob")], ["B", "A", "B", "A", "A", "B", "A", "B"], "exact_one_winner"),
        ([("A", "same-bot"), ("B", "same-bot")], ["A", "B", "A", "B", "A", "B", "A", "B"], "exact_one_winner"),
        ([("A", "same-bot"), ("B", "same-bot")], ["A", "B", "B", "A", "B", "A", "B", "A"], "exact_one_winner"),
        ([("A", "alice"), ("B", "bob"), ("C", "carol")], ["A", "B", "C", "A", "B", "C", "A", "B", "C"], "exact_one_winner"),
        ([("A", "alice"), ("B", "bob"), ("C", "carol")], ["A", "B", "C", "C", "B", "A", "B", "A", "C"], "exact_one_winner"),
        # 403 delete on fresh orphan backoff -> loser comment stays, then after +35s SAME agent retries and wins!
        ([("A", "alice")], ["A", "A", "A", "A", ("ADVANCE", 35), ("SPAWN_FUP", "alice", ["claim", str(ISSUE_NUM)])], "exact_one_winner"),
        # 403 delete on stall > half_stale -> A aborts cleanly even when DELETE comment returns 403!
        ([("A", "alice")], ["A", "A", ("ADVANCE", 16), "A", "A"], "zero_winners_clean"),
        # 403 delete on Step 6 abort (3P release between Step 4 and Step 6)
        ([("A", "alice")], ["A", "A", "A", ("3P", "release"), "A", "A"], "zero_winners_clean"),
        # 403 delete on 2 racers + 3P release
        ([("A", "alice"), ("B", "bob")], ["A", "B", "A", "B", ("3P", "release"), "A", "B", "A", "B"], "zero_winners_clean"),
    ]):
        sc = {
            "name": f"delete_403_{idx:02d}",
            "racers": rlist,
            "schedule": sched,
            "delete_403": True,
            "expect_final": exp,
        }
        if idx == 6:
            sc["initial_comments"] = [{"body": "<!-- backlog:claim -->\nClaimed by:\ncrashed-ghost", "age_sec": 1}]
            sc["followup_agent"] = "alice"
        if idx in (8, 9):
            sc["third_party_op"] = "release"
        scenarios.append(sc)

    # 8. Unprewarmed claimant labels (verifies I2/I3: losers never even POST /labels!) (4)
    for idx, seq in enumerate([
        ["A", "B", "A", "B", "A", "B", "A", "B"],
        ["B", "A", "B", "A", "B", "A", "B", "A"],
        ["A", "B", "B", "A", "A", "B", "B", "A"],
        ["A", "B", "C", "A", "B", "C", "A", "B", "C"],
    ]):
        rlist = [("A", "unwarm-a"), ("B", "unwarm-b"), ("C", "unwarm-c")] if idx == 3 else [("A", "unwarm-a"), ("B", "unwarm-b")]
        scenarios.append({
            "name": f"unprewarmed_{idx:02d}",
            "racers": rlist,
            "schedule": seq,
            "prewarm": False,
            "expect_final": "exact_one_winner",
        })

    return scenarios


class FineStubServer:
    """Multi-issue, fine-grained per-HTTP-op step-scheduled stub server.

    Unlike StepStubServer (which groups R2 and drains 3P atomically), every
    individual HTTP request (GET:issues, GET:issue, POST:comments, GET:comments,
    POST:issue_labels, DELETE:issue_label_del, DELETE:comment_del, PATCH:issue)
    for every controlled actor — including 3P, W2, and individual undo DELETEs —
    is a separate schedulable step. Also supports custom Date headers and
    drop-after-commit fault injection for documented residual-behaviour tests.
    """

    def __init__(self, actor_tokens: dict, num_issues: int = 3, date_mode: str = "normal", date_skew: int = 0):
        self.actor_tokens = actor_tokens
        self.date_mode = date_mode
        self.date_skew = date_skew
        self.lock = threading.Lock()
        self.cv = threading.Condition(self.lock)
        self.sim_time = BASE_TIME
        self.next_lid = 1
        self.next_cid = 100
        self.labels = {}
        self.label_by_name = {}
        for nm, col, desc in [
            ("P1", "#d73a4a", ""), ("P2", "#fbca04", ""), ("P3", "#c5def5", ""),
            ("in hand", "#0e8a16", ""), ("blocked", "#b60205", ""),
            ("idea", "#5319e7", ""), ("dropped", "#6a737d", ""),
        ]:
            self._add_label(nm, col, desc)
        self.issues = {}
        self.comments = {}
        for n in range(1, num_issues + 1):
            self.issues[n] = {
                "number": n, "title": f"Task {n}", "body": "",
                "state": "open", "label_ids": [self.label_by_name["P2"]],
                "user": {"login": "alice"},
                "created_at": iso_ts(self.sim_time - 600),
                "updated_at": iso_ts(self.sim_time - 600),
                "closed_at": None,
                "html_url": f"http://127.0.0.1/{REPO}/issues/{n}",
                "pull_request": None,
            }
            self.comments[n] = []
        self.controlled = set()
        self.waiting = {}
        self.drop_after_commit = set()
        self.trace = []
        self.midflight_i4_violations = []

        srv = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def send_response(self, code, message=None):
                self.log_request(code)
                self.send_response_only(code, message)
                self.send_header("Server", self.version_string())
                with srv.lock:
                    dm = srv.date_mode
                    t = srv.sim_time + srv.date_skew
                if dm == "normal":
                    self.send_header("Date", formatdate(t, usegmt=True))
                elif dm == "missing":
                    pass
                elif dm == "rfc850":
                    self.send_header("Date", "Friday, 18-Dec-26 13:20:00 GMT")
                elif dm == "asctime":
                    self.send_header("Date", "Fri Dec 18 13:20:00 2026")
                elif dm == "plus0000":
                    self.send_header("Date", "Fri, 18 Dec 2026 13:20:00 +0000")
                elif dm == "garbage":
                    self.send_header("Date", "not-a-date-at-all")

            def _send(self, code, obj=None):
                raw = b"" if obj is None else json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                if raw:
                    self.wfile.write(raw)

            def _actor(self):
                auth = self.headers.get("Authorization", "")
                return srv.actor_tokens.get(auth[6:].strip(), "UNK") if auth.startswith("token ") else "UNK"

            def _read_body(self):
                ln = int(self.headers.get("Content-Length", "0"))
                return json.loads(self.rfile.read(ln).decode("utf-8")) if ln > 0 else {}

            def _handle(self, method):
                actor = self._actor()
                path = urlparse(self.path).path
                body = self._read_body() if method in ("POST", "PATCH", "PUT") else {}
                op = srv._classify(method, path)
                gate = None
                if op is not None:
                    with srv.cv:
                        if actor in srv.controlled:
                            gate = {"op": op, "allow": threading.Event(), "done": threading.Event()}
                            srv.waiting[actor] = gate
                            srv.cv.notify_all()
                    if gate is not None:
                        gate["allow"].wait(timeout=STEP_TIMEOUT)
                code, resp, drop = srv._exec(actor, method, path, body, op)
                try:
                    if drop:
                        self.close_connection = True
                        try:
                            self.connection.shutdown(socket.SHUT_RDWR)
                        except Exception:
                            pass
                    else:
                        self._send(code, resp)
                except BrokenPipeError:
                    pass
                finally:
                    if gate is not None:
                        with srv.cv:
                            if srv.waiting.get(actor) is gate:
                                del srv.waiting[actor]
                            gate["done"].set()
                            srv.cv.notify_all()

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def do_PATCH(self):
                self._handle("PATCH")

            def do_DELETE(self):
                self._handle("DELETE")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thr = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thr.start()

    def _add_label(self, name, color, desc):
        lid = self.next_lid
        self.next_lid += 1
        self.labels[lid] = {"id": lid, "name": name, "color": color, "description": desc}
        self.label_by_name[name] = lid
        return self.labels[lid]

    def _classify(self, method, path):
        prefix = f"/api/v1/repos/{REPO}"
        if not path.startswith(prefix):
            return None
        sub = path[len(prefix):]
        if sub == "/labels":
            return None
        if sub == "/issues":
            return f"{method}:issues"
        if re.match(r"^/issues/\d+$", sub):
            return f"{method}:issue"
        if re.match(r"^/issues/\d+/comments$", sub):
            return f"{method}:comments"
        if re.match(r"^/issues/\d+/labels$", sub):
            return f"{method}:issue_labels"
        if re.match(r"^/issues/\d+/labels/\d+$", sub):
            return f"{method}:issue_label_del"
        if re.match(r"^/issues/comments/\d+$", sub):
            return f"{method}:comment_del"
        return None

    def _issue_obj(self, n):
        it = self.issues[n]
        lbls = [self.labels[l] for l in it["label_ids"] if l in self.labels]
        return {
            "number": n, "title": it["title"], "body": it["body"], "state": it["state"],
            "labels": lbls, "comments": len(self.comments[n]), "user": it["user"],
            "created_at": it["created_at"], "updated_at": it["updated_at"],
            "closed_at": it["closed_at"], "html_url": it["html_url"], "pull_request": None,
        }

    def _check_i4_locked(self, n, actor, op):
        lbls = [self.labels[l] for l in self.issues[n]["label_ids"] if l in self.labels]
        has_ih = any(l["name"] == "in hand" for l in lbls)
        claimants = [l["name"] for l in lbls if l["description"] == CLAIMANT_DESC]
        if has_ih and len(claimants) == 0:
            self.midflight_i4_violations.append(
                f"I4 mid-flight violation on #{n} after {actor} {op}: {[l['name'] for l in lbls]}"
            )

    def _exec(self, actor, method, path, body, op):
        prefix = f"/api/v1/repos/{REPO}"
        sub = path[len(prefix):] if path.startswith(prefix) else path
        with self.lock:
            drop = (actor, op) in self.drop_after_commit
            if drop:
                self.drop_after_commit.discard((actor, op))
            code, resp = 404, {"message": "not found"}
            if method == "GET" and sub == "/labels":
                code, resp = 200, list(self.labels.values())
            elif method == "POST" and sub == "/labels":
                nm = body.get("name", "")
                if nm in self.label_by_name:
                    code, resp = 201, self.labels[self.label_by_name[nm]]
                else:
                    code, resp = 201, self._add_label(nm, body.get("color", "#ededed"), body.get("description", ""))
            elif method == "GET" and sub == "/issues":
                code, resp = 200, [self._issue_obj(n) for n in sorted(self.issues) if self.issues[n]["state"] == "open"]
            elif re.match(r"^/issues/(\d+)$", sub):
                n = int(sub.rsplit("/", 1)[1])
                if method == "GET":
                    code, resp = 200, self._issue_obj(n)
                elif method == "PATCH":
                    if "state" in body:
                        self.issues[n]["state"] = body["state"]
                    self._check_i4_locked(n, actor, f"PATCH {sub}")
                    code, resp = 200, self._issue_obj(n)
            elif re.match(r"^/issues/(\d+)/comments$", sub):
                n = int(sub.split("/")[2])
                if method == "GET":
                    code, resp = 200, list(self.comments[n])
                elif method == "POST":
                    cid = self.next_cid
                    self.next_cid += 1
                    cm = {"id": cid, "body": body.get("body", ""), "user": {"login": "alice"}, "created_at": iso_ts(self.sim_time)}
                    self.comments[n].append(cm)
                    code, resp = 201, cm
            elif re.match(r"^/issues/comments/(\d+)$", sub):
                cid = int(sub.rsplit("/", 1)[1])
                if method == "DELETE":
                    removed = False
                    for n in self.comments:
                        before = len(self.comments[n])
                        self.comments[n] = [c for c in self.comments[n] if c["id"] != cid]
                        if len(self.comments[n]) < before:
                            removed = True
                    code, resp = (204, None) if removed else (404, {"message": "not found"})
            elif re.match(r"^/issues/(\d+)/labels$", sub):
                n = int(sub.split("/")[2])
                if method == "POST":
                    for lid in body.get("labels", []):
                        if lid in self.labels and lid not in self.issues[n]["label_ids"]:
                            self.issues[n]["label_ids"].append(lid)
                    self._check_i4_locked(n, actor, f"POST {sub}")
                    code, resp = 200, [self.labels[l] for l in self.issues[n]["label_ids"]]
            elif re.match(r"^/issues/(\d+)/labels/(\d+)$", sub):
                parts = sub.split("/")
                n, lid = int(parts[2]), int(parts[4])
                if method == "DELETE":
                    if lid in self.issues[n]["label_ids"]:
                        self.issues[n]["label_ids"].remove(lid)
                        code, resp = 204, None
                    else:
                        code, resp = 404, {"message": "not found"}
                    self._check_i4_locked(n, actor, f"DELETE {sub}")
            self.trace.append((actor, method, sub, code, drop))
            return code, resp, drop

    def step(self, actor, proc, expected_op=None):
        deadline = time.monotonic() + STEP_TIMEOUT
        with self.cv:
            while True:
                if actor in self.waiting:
                    gate = self.waiting[actor]
                    break
                if proc.poll() is not None:
                    return "EXITED"
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError(f"timeout waiting for {actor}; trace={self.trace}")
                self.cv.wait(timeout=min(0.02, rem))
        op = gate["op"]
        if expected_op and op != expected_op:
            raise AssertionError(f"expected {expected_op} for {actor}, got {op}; trace={self.trace}")
        gate["allow"].set()
        if not gate["done"].wait(timeout=STEP_TIMEOUT):
            raise TimeoutError(f"timeout completing {actor} {op}; trace={self.trace}")
        return op

    def wait_until_paused(self, actor, proc):
        deadline = time.monotonic() + STEP_TIMEOUT
        with self.cv:
            while actor not in self.waiting:
                if proc.poll() is not None:
                    return "EXITED"
                if time.monotonic() > deadline:
                    raise TimeoutError(f"timeout pausing {actor}; trace={self.trace}")
                self.cv.wait(timeout=0.02)
            return self.waiting[actor]["op"]

    def free(self, actor):
        with self.cv:
            self.controlled.discard(actor)
            if actor in self.waiting:
                self.waiting[actor]["allow"].set()
            self.cv.notify_all()

    def free_all(self):
        with self.cv:
            self.controlled.clear()
            for g in list(self.waiting.values()):
                g["allow"].set()
            self.cv.notify_all()

    def labels_of(self, n):
        with self.lock:
            return [self.labels[l]["name"] for l in self.issues[n]["label_ids"]]

    def close(self):
        self.free_all()
        self.httpd.shutdown()
        self.httpd.server_close()


def _mk_fine_env(sdir, name, base_url, agent, stale="30", extra=None):
    rd = os.path.join(sdir, f"rt-{name}")
    os.makedirs(rd, mode=0o700, exist_ok=True)
    tf = os.path.join(sdir, f"tok-{name}")
    tok = f"tok-{name}"
    with open(tf, "w") as f:
        f.write(tok + "\n")
    os.chmod(tf, 0o600)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": rd, "TMPDIR": rd, "XDG_RUNTIME_DIR": rd,
        "LC_ALL": "C", "LANG": "C",
        "BACKLOG_FORGEJO_URL": base_url, "BACKLOG_FORGEJO_REPO": REPO,
        "BACKLOG_FORGEJO_TOKEN_FILE": tf, "BACKLOG_AGENT": agent,
        "BACKLOG_ALLOW_HTTP": "1", "BACKLOG_CLAIM_SETTLE": "0",
        "BACKLOG_CLAIM_STALE_SEC": str(stale),
    }
    if extra:
        env.update(extra)
    return tok, env


def _spawn_fine(backlog_script, env, args):
    return subprocess.Popen(
        ["bash", backlog_script] + args,
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )


def run_fine_grained_cases(backlog_script: str, work_root: str):
    """Run fine-grained step-6/undo/3P interleavings + named ATK-1,2,4,6,8 +
    explicitly labeled DOCUMENTED RESIDUAL (J6) cases ATK-3 & ATK-5.

    Returns (invariant_results, residual_results) where each entry is
    (name, ok_bool, msg).
    """
    inv_results = []
    res_results = []

    def check_case(name, fn, bucket):
        sdir = tempfile.mkdtemp(prefix=f"fg-{name}-", dir=work_root)
        try:
            fn(sdir)
            bucket.append((name, True, ""))
        except Exception as exc:
            bucket.append((name, False, str(exc)))
        finally:
            shutil.rmtree(sdir, ignore_errors=True)

    # 1. 12 fine-grained interleavings of A's Step-6 (POST:labels, W2 GET:issue,
    #    W2 GET:comments, individual undo DELETEs) with 3P's individual release
    #    steps (GET:issue, POST:comments [epoch marker], DELETE in hand, DELETE alice).
    fine_3p_schedules = [
        # (label, steps_after_A_step4_win)
        # Every step is ("A", expected_or_None) or ("3P", expected_or_None)
        ("post_then_3p_marker_then_w2_then_3p_dels",
         [("A", "POST:issue_labels"), ("3P", "GET:issue"), ("3P", "POST:comments"),
          ("A", "GET:issue"), ("A", "GET:comments"), ("3P", "DELETE:issue_label_del"),
          ("3P", "DELETE:issue_label_del"), ("A", None), ("A", None), ("A", None)]),
        ("post_then_3p_all_then_w2",
         [("A", "POST:issue_labels"), ("3P", "GET:issue"), ("3P", "POST:comments"),
          ("3P", "DELETE:issue_label_del"), ("3P", "DELETE:issue_label_del"),
          ("A", "GET:issue"), ("A", "GET:comments"), ("A", "DELETE:comment_del")]),
        ("3p_marker_before_post_then_w2",
         [("3P", "GET:issue"), ("3P", "GET:comments"), ("3P", "POST:comments"),
          ("A", "POST:issue_labels"), ("A", "GET:issue"), ("A", "GET:comments"),
          ("A", "DELETE:issue_label_del"), ("A", "DELETE:issue_label_del"), ("A", "DELETE:comment_del")]),
        ("post_then_w2i_then_3p_marker_then_w2c",
         [("A", "POST:issue_labels"), ("A", "GET:issue"), ("3P", "GET:issue"),
          ("3P", "POST:comments"), ("A", "GET:comments"), ("A", "DELETE:issue_label_del"),
          ("3P", "DELETE:issue_label_del"), ("A", "DELETE:issue_label_del"), ("3P", "DELETE:issue_label_del")]),
        ("post_then_3p_marker_then_w2i_then_3p_del_ih_then_w2c",
         [("A", "POST:issue_labels"), ("3P", "GET:issue"), ("3P", "POST:comments"),
          ("A", "GET:issue"), ("3P", "DELETE:issue_label_del"), ("A", "GET:comments"),
          ("A", "DELETE:issue_label_del"), ("A", "DELETE:issue_label_del"), ("3P", "DELETE:issue_label_del")]),
        ("post_then_3p_marker_then_3p_del_ih_then_w2_then_3p_del_cl",
         [("A", "POST:issue_labels"), ("3P", "GET:issue"), ("3P", "POST:comments"),
          ("3P", "DELETE:issue_label_del"), ("A", "GET:issue"), ("A", "GET:comments"),
          ("A", "DELETE:issue_label_del"), ("3P", "DELETE:issue_label_del"), ("A", "DELETE:comment_del")]),
        ("post_then_3p_get_then_w2_then_3p_marker",
         [("A", "POST:issue_labels"), ("3P", "GET:issue"), ("A", "GET:issue"),
          ("A", "GET:comments"), ("3P", "POST:comments"), ("3P", "DELETE:issue_label_del"),
          ("3P", "DELETE:issue_label_del")]),
        ("post_then_w2_complete_then_3p_release",
         [("A", "POST:issue_labels"), ("A", "GET:issue"), ("A", "GET:comments"),
          ("3P", "GET:issue"), ("3P", "POST:comments"), ("3P", "DELETE:issue_label_del"),
          ("3P", "DELETE:issue_label_del")]),
        ("3p_get_before_post_then_post_then_3p_marker_then_w2",
         [("3P", "GET:issue"), ("3P", "GET:comments"), ("A", "POST:issue_labels"),
          ("3P", "POST:comments"), ("A", "GET:issue"), ("A", "GET:comments"),
          ("A", "DELETE:issue_label_del"), ("A", "DELETE:issue_label_del"), ("A", "DELETE:comment_del")]),
        ("post_then_3p_marker_then_w2_then_undo_del_ih_then_3p_del_ih",
         [("A", "POST:issue_labels"), ("3P", "GET:issue"), ("3P", "POST:comments"),
          ("A", "GET:issue"), ("A", "GET:comments"), ("A", "DELETE:issue_label_del"),
          ("3P", "DELETE:issue_label_del"), ("3P", "DELETE:issue_label_del"), ("A", "DELETE:issue_label_del")]),
        ("3p_block_interleaved_post_w2",
         [("A", "POST:issue_labels"), ("3P", "GET:issue"), ("3P", "POST:comments"),
          ("A", "GET:issue"), ("3P", "POST:issue_labels"), ("A", "GET:comments"),
          ("A", "DELETE:issue_label_del"), ("3P", "DELETE:issue_label_del")]),
        ("3p_done_interleaved_post_w2",
         [("A", "POST:issue_labels"), ("3P", "GET:issue"), ("3P", "POST:comments"),
          ("A", "GET:issue"), ("3P", "PATCH:issue"), ("A", "GET:comments"),
          ("A", "DELETE:issue_label_del"), ("3P", "DELETE:issue_label_del")]),
    ]

    for lbl, steps in fine_3p_schedules:
        def _run_fine_3p(sdir, lbl=lbl, steps=steps):
            tA, eA = _mk_fine_env(sdir, "A", "http://x", "alice")
            t3, e3 = _mk_fine_env(sdir, "3P", "http://x", "ops")
            srv = FineStubServer({tA: "A", t3: "3P"}, num_issues=1)
            url = f"http://127.0.0.1:{srv.port}"
            eA["BACKLOG_FORGEJO_URL"] = url
            e3["BACKLOG_FORGEJO_URL"] = url
            srv.controlled = {"A", "3P"}
            pA = _spawn_fine(backlog_script, eA, ["claim", "1"])
            op3 = "block" if "block" in lbl else ("done" if "done" in lbl else "release")
            args3 = ["block", "1", "blocked"] if op3 == "block" else (["done", "1", "done"] if op3 == "done" else ["release", "1"])
            p3 = _spawn_fine(backlog_script, e3, args3)
            try:
                # Advance A through Step 1..Step 4 (WIN)
                srv.step("A", pA, "GET:issue")
                srv.step("A", pA, "POST:comments")
                srv.step("A", pA, "GET:issue")
                srv.step("A", pA, "GET:comments")
                for who, exp_op in steps:
                    srv.step(who, pA if who == "A" else p3, exp_op)
                srv.free_all()
                pA.communicate(timeout=STEP_TIMEOUT)
                p3.communicate(timeout=STEP_TIMEOUT)
                if srv.midflight_i4_violations:
                    raise AssertionError("; ".join(srv.midflight_i4_violations))
                lbls = srv.labels_of(1)
                st = srv.issues[1]["state"]
                if "in hand" in lbls or "alice" in lbls:
                    raise AssertionError(f"leftover claim labels: state={st} labels={lbls} rcA={pA.returncode} rc3={p3.returncode}")
                if op3 == "block" and "blocked" not in lbls:
                    raise AssertionError(f"expected blocked label: {lbls}")
                if op3 == "done" and st != "closed":
                    raise AssertionError(f"expected closed state: {st}")
            finally:
                for p in (pA, p3):
                    if p.poll() is None:
                        p.kill()
                        p.wait()
                srv.close()
        check_case(f"3p_fine_{lbl}", _run_fine_3p, inv_results)

    # 2. Named ATK-1a & ATK-1b: `next --to` race (J1 / R5-H1)
    def _atk1a(sdir):
        tA, eA = _mk_fine_env(sdir, "A", "http://x", "defA")
        tB, eB = _mk_fine_env(sdir, "B", "http://x", "defB")
        srv = FineStubServer({tA: "A", tB: "B"}, num_issues=3)
        url = f"http://127.0.0.1:{srv.port}"
        eA["BACKLOG_FORGEJO_URL"] = url
        eB["BACKLOG_FORGEJO_URL"] = url
        srv.controlled = {"A", "B"}
        pA = _spawn_fine(backlog_script, eA, ["next", "--to", "alice"])
        pB = _spawn_fine(backlog_script, eB, ["next", "--to", "bob"])
        try:
            srv.step("A", pA, "GET:issues")
            srv.step("B", pB, "GET:issues")
            srv.free("A")
            outA, _ = pA.communicate(timeout=STEP_TIMEOUT)
            srv.free("B")
            outB, _ = pB.communicate(timeout=STEP_TIMEOUT)
            assert pA.returncode == 0 and pB.returncode == 0, f"rcs={(pA.returncode, pB.returncode)}"
            assert outA.splitlines()[0].startswith("#1 "), f"A got {outA!r}"
            assert outB.splitlines()[0].startswith("#2 "), f"B must skip #1 and claim #2, got {outB!r}"
            assert srv.labels_of(1) == ["P2", "in hand", "alice"], f"#1 labels={srv.labels_of(1)}"
            assert srv.labels_of(2) == ["P2", "in hand", "bob"], f"#2 labels={srv.labels_of(2)}"
            assert not srv.midflight_i4_violations
        finally:
            srv.close()

    def _atk1b(sdir):
        tA, eA = _mk_fine_env(sdir, "A", "http://x", "defA")
        tB, eB = _mk_fine_env(sdir, "B", "http://x", "defB")
        srv = FineStubServer({tA: "A", tB: "B"}, num_issues=1)
        url = f"http://127.0.0.1:{srv.port}"
        eA["BACKLOG_FORGEJO_URL"] = url
        eB["BACKLOG_FORGEJO_URL"] = url
        srv.controlled = {"A", "B"}
        pA = _spawn_fine(backlog_script, eA, ["next", "--to", "alice"])
        pB = _spawn_fine(backlog_script, eB, ["next", "--to", "bob"])
        try:
            srv.step("A", pA, "GET:issues")
            srv.step("B", pB, "GET:issues")
            srv.free("A")
            outA, _ = pA.communicate(timeout=STEP_TIMEOUT)
            srv.free("B")
            outB, _ = pB.communicate(timeout=STEP_TIMEOUT)
            assert pA.returncode == 0 and pB.returncode == 0
            assert outA.splitlines()[0].startswith("#1 ")
            assert "nothing queued" in outB, f"B must not reassign #1; got {outB!r}"
            assert srv.labels_of(1) == ["P2", "in hand", "alice"]
        finally:
            srv.close()

    check_case("ATK-1a_next_to_skips_in_hand", _atk1a, inv_results)
    check_case("ATK-1b_next_to_single_issue_no_reassign", _atk1b, inv_results)

    # 3. Named ATK-2a & ATK-2b: Step-6 undo vs new-epoch same-name winner (J2 / R5-H2)
    def _atk2a(sdir):
        tA, eA = _mk_fine_env(sdir, "A", "http://x", "same-bot")
        t3, e3 = _mk_fine_env(sdir, "3P", "http://x", "ops")
        tB, eB = _mk_fine_env(sdir, "B", "http://x", "same-bot")
        srv = FineStubServer({tA: "A", t3: "3P", tB: "B"}, num_issues=1)
        url = f"http://127.0.0.1:{srv.port}"
        for e in (eA, e3, eB):
            e["BACKLOG_FORGEJO_URL"] = url
        srv.controlled = {"A"}
        pA = _spawn_fine(backlog_script, eA, ["claim", "1"])
        try:
            srv.step("A", pA, "GET:issue")
            srv.step("A", pA, "POST:comments")
            srv.step("A", pA, "GET:issue")
            srv.step("A", pA, "GET:comments")
            srv.step("A", pA, "POST:issue_labels")
            p3 = _spawn_fine(backlog_script, e3, ["release", "1"])
            p3.communicate(timeout=STEP_TIMEOUT)
            srv.step("A", pA, "GET:issue")
            srv.step("A", pA, "GET:comments")
            paused = srv.wait_until_paused("A", pA)
            assert paused == "DELETE:comment_del", f"expected ZERO label DELETEs (pause at comment_del), got {paused}"
            pB = _spawn_fine(backlog_script, eB, ["claim", "1"])
            pB.communicate(timeout=STEP_TIMEOUT)
            srv.free("A")
            pA.communicate(timeout=STEP_TIMEOUT)
            assert pA.returncode == 7 and pB.returncode == 0
            assert srv.labels_of(1) == ["P2", "in hand", "same-bot"], f"labels={srv.labels_of(1)}"
            assert not srv.midflight_i4_violations
        finally:
            srv.close()

    def _atk2b(sdir):
        # Newer-epoch claim by B (different OR same name) already exists when A re-reads W2
        tA, eA = _mk_fine_env(sdir, "A", "http://x", "alice")
        t3, e3 = _mk_fine_env(sdir, "3P", "http://x", "ops")
        tB, eB = _mk_fine_env(sdir, "B", "http://x", "bob")
        srv = FineStubServer({tA: "A", t3: "3P", tB: "B"}, num_issues=1)
        url = f"http://127.0.0.1:{srv.port}"
        for e in (eA, e3, eB):
            e["BACKLOG_FORGEJO_URL"] = url
        srv.controlled = {"A"}
        pA = _spawn_fine(backlog_script, eA, ["claim", "1"])
        try:
            srv.step("A", pA, "GET:issue")
            srv.step("A", pA, "POST:comments")
            srv.step("A", pA, "GET:issue")
            srv.step("A", pA, "GET:comments")
            # 3P releases, B claims in new epoch, THEN A posts [in hand, alice] and re-reads W2!
            p3 = _spawn_fine(backlog_script, e3, ["release", "1"])
            p3.communicate(timeout=STEP_TIMEOUT)
            pB = _spawn_fine(backlog_script, eB, ["claim", "1"])
            pB.communicate(timeout=STEP_TIMEOUT)
            srv.step("A", pA, "POST:issue_labels")
            srv.step("A", pA, "GET:issue")
            srv.step("A", pA, "GET:comments")
            # J2: newer-epoch claim exists -> A touches ZERO labels, goes straight to DELETE:comment_del!
            paused = srv.wait_until_paused("A", pA)
            assert paused == "DELETE:comment_del", f"newer-epoch claim present; expected ZERO label DELETEs, got {paused}"
            srv.free("A")
            pA.communicate(timeout=STEP_TIMEOUT)
            assert pA.returncode == 7 and pB.returncode == 0
            assert "in hand" in srv.labels_of(1) and "bob" in srv.labels_of(1)
            assert not srv.midflight_i4_violations
        finally:
            srv.close()

    check_case("ATK-2a_step6_undo_skips_absent_labels", _atk2a, inv_results)
    check_case("ATK-2b_step6_undo_touches_no_labels_on_newer_epoch_claim", _atk2b, inv_results)

    # 4. Named ATK-4a & ATK-4b: `claim N --to` reassignment vs release / block (J3 / R5-M3)
    def _atk4(sdir, op3):
        tA, eA = _mk_fine_env(sdir, "A", "http://x", "alice")
        tR, eR = _mk_fine_env(sdir, "R", "http://x", "bob")
        t3, e3 = _mk_fine_env(sdir, "3P", "http://x", "ops")
        srv = FineStubServer({tA: "A", tR: "R", t3: "3P"}, num_issues=1)
        url = f"http://127.0.0.1:{srv.port}"
        for e in (eA, eR, e3):
            e["BACKLOG_FORGEJO_URL"] = url
        pA = _spawn_fine(backlog_script, eA, ["claim", "1"])
        pA.communicate(timeout=STEP_TIMEOUT)
        srv.controlled = {"R"}
        pR = _spawn_fine(backlog_script, eR, ["claim", "1", "--to", "bob"])
        try:
            srv.step("R", pR, "GET:issue")
            srv.step("R", pR, "GET:comments")
            args3 = ["release", "1"] if op3 == "release" else ["block", "1", "wait"]
            p3 = _spawn_fine(backlog_script, e3, args3)
            p3.communicate(timeout=STEP_TIMEOUT)
            srv.free("R")
            pR.communicate(timeout=STEP_TIMEOUT)
            assert pR.returncode == 7, f"expected rc=7, got {pR.returncode}"
            expected_lbls = ["P2"] if op3 == "release" else ["P2", "blocked"]
            assert srv.labels_of(1) == expected_lbls, f"expected {expected_lbls}, got {srv.labels_of(1)}"
            assert not srv.midflight_i4_violations
        finally:
            srv.close()

    check_case("ATK-4a_reassign_to_vs_release", lambda d: _atk4(d, "release"), inv_results)
    check_case("ATK-4b_reassign_to_vs_block", lambda d: _atk4(d, "block"), inv_results)

    # 5. Named ATK-6: SIGKILL mid-undo -> winner self-heals stale claimant label (J5 / R5-L1)
    def _atk6(sdir):
        tA, eA = _mk_fine_env(sdir, "A", "http://x", "alice")
        t3, e3 = _mk_fine_env(sdir, "3P", "http://x", "ops")
        tB, eB = _mk_fine_env(sdir, "B", "http://x", "bob")
        srv = FineStubServer({tA: "A", t3: "3P", tB: "B"}, num_issues=1)
        url = f"http://127.0.0.1:{srv.port}"
        for e in (eA, e3, eB):
            e["BACKLOG_FORGEJO_URL"] = url
        srv.controlled = {"A", "3P"}
        pA = _spawn_fine(backlog_script, eA, ["claim", "1"])
        try:
            srv.step("A", pA, "GET:issue")
            srv.step("A", pA, "POST:comments")
            srv.step("A", pA, "GET:issue")
            srv.step("A", pA, "GET:comments")
            srv.step("A", pA, "POST:issue_labels")
            p3 = _spawn_fine(backlog_script, e3, ["release", "1"])
            srv.step("3P", p3, "GET:issue")
            srv.step("3P", p3, "POST:comments")
            p3.kill()
            p3.wait()
            srv.step("A", pA, "GET:issue")
            srv.step("A", pA, "GET:comments")
            srv.step("A", pA, "DELETE:issue_label_del")  # deletes in hand
            srv.wait_until_paused("A", pA)  # paused right before DELETE alice
            pA.kill()
            pA.wait()
            assert srv.labels_of(1) == ["P2", "alice"], f"mid={srv.labels_of(1)}"
            pB = _spawn_fine(backlog_script, eB, ["claim", "1"])
            pB.communicate(timeout=STEP_TIMEOUT)
            assert pB.returncode == 0
            assert srv.labels_of(1) == ["P2", "in hand", "bob"], f"stale alice not self-healed: {srv.labels_of(1)}"
            assert not srv.midflight_i4_violations
        finally:
            srv.close()

    check_case("ATK-6_winner_self_heals_stale_claimant", _atk6, inv_results)

    # 6. Named ATK-8: Date header edge cases & strict numeric bounds/overflows (J4 / R5-M2)
    atk8_date_cases = [
        ("missing", 0, 60, "30", 0, "missing_date_stalled_solo"),
        ("rfc850", 0, 0, "30", 0, "rfc850_date"),
        ("asctime", 0, 0, "30", 0, "asctime_date"),
        ("plus0000", 0, 0, "30", 0, "plus0000_date"),
        ("garbage", 0, 0, "30", 0, "garbage_date"),
        ("normal", +20, 0, "30", 7, "proxy_date_ahead_20s"),
        ("normal", -20, 0, "30", 0, "proxy_date_behind_20s"),
        ("normal", 0, 1, "1", 0, "stale_1_cross_1s_tick"),
        ("normal", 0, 2, "1", 7, "stale_1_cross_2s_tick"),
    ]
    for dm, skew, adv, stale_v, exp_rc, cname in atk8_date_cases:
        def _atk8_d(sdir, dm=dm, skew=skew, adv=adv, stale_v=stale_v, exp_rc=exp_rc):
            tA, eA = _mk_fine_env(sdir, "A", "http://x", "alice", stale=stale_v)
            srv = FineStubServer({tA: "A"}, num_issues=1, date_mode=dm, date_skew=skew)
            eA["BACKLOG_FORGEJO_URL"] = f"http://127.0.0.1:{srv.port}"
            try:
                if adv:
                    srv.controlled = {"A"}
                    pA = _spawn_fine(backlog_script, eA, ["claim", "1"])
                    srv.step("A", pA, "GET:issue")
                    srv.step("A", pA, "POST:comments")
                    with srv.lock:
                        srv.sim_time += adv
                    srv.free("A")
                else:
                    pA = _spawn_fine(backlog_script, eA, ["claim", "1"])
                _, errA = pA.communicate(timeout=STEP_TIMEOUT)
                assert pA.returncode == exp_rc, f"expected rc={exp_rc}, got {pA.returncode} err={errA!r}"
                assert "integer expected" not in errA, f"raw bash error: {errA!r}"
            finally:
                srv.close()
        check_case(f"ATK-8_{cname}", _atk8_d, inv_results)

    atk8_numeric_rejects = [
        ("stale_0", {"BACKLOG_CLAIM_STALE_SEC": "0"}),
        ("stale_86401", {"BACKLOG_CLAIM_STALE_SEC": "86401"}),
        ("stale_overflow_2pow63", {"BACKLOG_CLAIM_STALE_SEC": "9223372036854775808"}),
        ("stale_overflow_huge", {"BACKLOG_CLAIM_STALE_SEC": "99999999999999999999"}),
        ("stale_octal_010", {"BACKLOG_CLAIM_STALE_SEC": "010"}),
        ("stale_neg", {"BACKLOG_CLAIM_STALE_SEC": "-1"}),
        ("settle_neg", {"BACKLOG_CLAIM_SETTLE": "-1"}),
        ("settle_61", {"BACKLOG_CLAIM_SETTLE": "61"}),
        ("settle_60_1", {"BACKLOG_CLAIM_SETTLE": "60.1"}),
        ("settle_sci", {"BACKLOG_CLAIM_SETTLE": "1e2"}),
        ("connect_timeout_0", {"BACKLOG_CONNECT_TIMEOUT": "0"}),
        ("max_time_huge", {"BACKLOG_MAX_TIME": "99999999999999999999"}),
        ("git_timeout_bad", {"BACKLOG_GIT_TIMEOUT": "abc"}),
    ]
    for cname, extra_env in atk8_numeric_rejects:
        def _atk8_num(sdir, extra_env=extra_env):
            _, eA = _mk_fine_env(sdir, "A", "http://127.0.0.1:1", "alice", extra=extra_env)
            p = _spawn_fine(backlog_script, eA, ["status", "--offline"])
            _, err = p.communicate(timeout=STEP_TIMEOUT)
            assert p.returncode == 2, f"expected rc=2, got {p.returncode} err={err!r}"
            assert "integer expected" not in err, f"raw bash arithmetic error: {err!r}"
        check_case(f"ATK-8_{cname}", _atk8_num, inv_results)

    # 7. DOCUMENTED RESIDUAL BEHAVIOUR (J6) — labeled honestly, NOT I1-I4 passes.
    #    Verifies the documented non-CAS residual behaviour AND recovery via release + claim.
    def _atk3_residual(sdir):
        tA, eA = _mk_fine_env(sdir, "A", "http://x", "alice")
        t3, e3 = _mk_fine_env(sdir, "3P", "http://x", "ops")
        tB, eB = _mk_fine_env(sdir, "B", "http://x", "bob")
        tC, eC = _mk_fine_env(sdir, "C", "http://x", "carol")
        srv = FineStubServer({tA: "A", t3: "3P", tB: "B", tC: "C"}, num_issues=1)
        url = f"http://127.0.0.1:{srv.port}"
        for e in (eA, e3, eB, eC):
            e["BACKLOG_FORGEJO_URL"] = url
        srv.controlled = {"A", "3P"}
        pA = _spawn_fine(backlog_script, eA, ["claim", "1"])
        try:
            srv.step("A", pA, "GET:issue")
            srv.step("A", pA, "POST:comments")
            srv.step("A", pA, "GET:issue")
            srv.step("A", pA, "GET:comments")
            srv.step("A", pA, "POST:issue_labels")
            p3 = _spawn_fine(backlog_script, e3, ["release", "1"])
            srv.step("3P", p3, "GET:issue")
            srv.step("3P", p3, "POST:comments")
            srv.step("A", pA, "GET:issue")
            srv.step("A", pA, "GET:comments")
            paused = srv.wait_until_paused("A", pA)
            assert paused == "DELETE:issue_label_del"
            srv.free("3P")
            p3.communicate(timeout=STEP_TIMEOUT)
            pB = _spawn_fine(backlog_script, eB, ["claim", "1"])
            pB.communicate(timeout=STEP_TIMEOUT)
            assert pB.returncode == 0 and srv.labels_of(1) == ["P2", "in hand", "bob"]
            srv.free("A")
            pA.communicate(timeout=STEP_TIMEOUT)
            # Documented residual: A's queued DELETE in hand leaves ['P2', 'bob'] (missing in hand)
            assert pA.returncode == 7 and srv.labels_of(1) == ["P2", "bob"], f"residual state={srv.labels_of(1)}"
            # Recovery: `backlog release 1` then `backlog claim 1` cleanly restores backed state!
            pRel = _spawn_fine(backlog_script, e3, ["release", "1"])
            pRel.communicate(timeout=STEP_TIMEOUT)
            assert pRel.returncode == 0 and srv.labels_of(1) == ["P2"], f"after release={srv.labels_of(1)}"
            pC = _spawn_fine(backlog_script, eC, ["claim", "1"])
            pC.communicate(timeout=STEP_TIMEOUT)
            assert pC.returncode == 0 and srv.labels_of(1) == ["P2", "in hand", "carol"]
        finally:
            srv.close()

    def _atk5_lost_resp_residual(sdir):
        tA, eA = _mk_fine_env(sdir, "A", "http://x", "alice")
        t3, e3 = _mk_fine_env(sdir, "3P", "http://x", "ops")
        tB, eB = _mk_fine_env(sdir, "B", "http://x", "bob")
        srv = FineStubServer({tA: "A", t3: "3P", tB: "B"}, num_issues=1)
        url = f"http://127.0.0.1:{srv.port}"
        for e in (eA, e3, eB):
            e["BACKLOG_FORGEJO_URL"] = url
        srv.drop_after_commit.add(("A", "POST:issue_labels"))
        try:
            pA = _spawn_fine(backlog_script, eA, ["claim", "1"])
            pA.communicate(timeout=STEP_TIMEOUT)
            post_cnt = sum(1 for _, m, p, _, _ in srv.trace if m == "POST" and p.endswith("/labels") and "/issues/" in p)
            # Documented residual: exit 4, zero retry, labels left on Forgejo
            assert pA.returncode == 4 and post_cnt == 1 and srv.labels_of(1) == ["P2", "in hand", "alice"]
            # Recovery: `backlog release 1` then `backlog claim 1` cleanly restores!
            pRel = _spawn_fine(backlog_script, e3, ["release", "1"])
            pRel.communicate(timeout=STEP_TIMEOUT)
            assert pRel.returncode == 0 and srv.labels_of(1) == ["P2"]
            pB = _spawn_fine(backlog_script, eB, ["claim", "1"])
            pB.communicate(timeout=STEP_TIMEOUT)
            assert pB.returncode == 0 and srv.labels_of(1) == ["P2", "in hand", "bob"]
        finally:
            srv.close()

    check_case("DOCUMENTED_RESIDUAL_ATK-3_non_cas_undo_recoverable", _atk3_residual, res_results)
    check_case("DOCUMENTED_RESIDUAL_ATK-5_lost_step6_resp_recoverable", _atk5_lost_resp_residual, res_results)

    return inv_results, res_results


def main():
    if len(sys.argv) < 2:
        print("usage: claim_interleave.py /path/to/skills/backlog/backlog [workers]", file=sys.stderr)
        return 2
    backlog_script = os.path.abspath(sys.argv[1])
    workers = int(sys.argv[2]) if len(sys.argv) >= 3 else min(12, max(4, (os.cpu_count() or 4)))

    scenarios = build_scenarios()
    work_root = tempfile.mkdtemp(prefix="bl-interleave-")
    passed = 0
    failed = []
    res_passed = 0
    res_failed = []
    t0 = time.monotonic()
    try:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(run_scenario, backlog_script, work_root, sc) for sc in scenarios]
            for fut in as_completed(futs):
                sname, ok, msg = fut.result()
                if ok:
                    passed += 1
                else:
                    failed.append((sname, msg))
        inv_fine, res_fine = run_fine_grained_cases(backlog_script, work_root)
        for sname, ok, msg in inv_fine:
            if ok:
                passed += 1
            else:
                failed.append((sname, msg))
        for sname, ok, msg in res_fine:
            if ok:
                res_passed += 1
            else:
                res_failed.append((sname, msg))
    finally:
        shutil.rmtree(work_root, ignore_errors=True)

    elapsed = time.monotonic() - t0
    inv_total = passed + len(failed)
    res_total = res_passed + len(res_failed)
    print(
        f"INTERLEAVE_SUMMARY invariant_orderings={inv_total} passed={passed} failed={len(failed)} "
        f"documented_residual_recovery={res_passed}/{res_total} total={inv_total + res_total} elapsed={elapsed:.2f}s"
    )
    for sname, msg in failed[:20]:
        print(f"FAIL {sname}: {msg}", file=sys.stderr)
    for sname, msg in res_failed[:20]:
        print(f"FAIL {sname}: {msg}", file=sys.stderr)
    return 0 if (not failed and not res_failed) else 1


if __name__ == "__main__":
    sys.exit(main())
