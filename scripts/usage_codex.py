#!/usr/bin/python3
"""Codex: the ChatGPT plan Codex is signed in with.

Configured: Codex is on this machine and has a ChatGPT sign-in
(~/.codex/auth.json). An API key is none: it pays by the token and has no
plan. Nothing of the sign-in is read but whether there is one, of which
kind, and whose.

Subscribed: Codex keeps its sign-in to itself, so the limits are asked of
Codex: its app-server is started (`codex app-server`, read-only), asked
`account/rateLimits/read` over its own JSON-RPC, and ended. It gives the
plan's name and what is used of its windows (the 5-hour one, the week,
and a model's own when it has one). Starting Codex is not free, so an
answer stands for some minutes.
"""

import json
import os
import select
import shutil
import subprocess
import sys
import time
from pathlib import Path

# no __pycache__ beside the scripts
sys.dont_write_bytecode = True

from usage_lib import Answer, Credential, Failed, Limit, main, moment, number, percent, read_json

ID = "codex"
NAME = "ChatGPT"
# an answer stands this long: asking starts a program
TTL = 300
# how long each of Codex's answers is waited for
WAIT = 8
PLANS = {
    "free": "Free",
    "go": "Go",
    "plus": "Plus",
    "pro": "Pro 200",
    "prolite": "Pro 100",
    "promax": "Pro 500",
    "team": "Business",
    "self_serve_business_usage_based": "Business",
    "self_serve_business_prolite": "Business Premium",
    "business": "Enterprise",
    "enterprise": "Enterprise",
    "edu": "Edu",
    "edu_plus": "Edu Plus",
    "edu_pro": "Edu Pro",
}


def binary():
    """Codex, where a shell would find it or where it is usually put: the
    bar's own PATH is short."""
    home = Path.home()
    places = [home / ".local/bin", home / ".npm-packages/bin", home / ".npm-global/bin", home / ".bun/bin", home / ".local/share/mise/shims"]
    return shutil.which("codex") or next((str(p / "codex") for p in places if (p / "codex").is_file()), "")


def credential():
    auth = read_json(Path.home() / ".codex" / "auth.json")
    if not isinstance(auth, dict):
        return Credential(missing="not signed in with ChatGPT: codex login")
    mode = auth.get("auth_mode")
    if mode == "apikey" or (mode is None and auth.get("OPENAI_API_KEY")):
        return Credential(missing="signed in with an API key, which has no plan")
    tokens = auth.get("tokens") if isinstance(auth.get("tokens"), dict) else {}
    codex = binary()
    if not codex:
        return Credential(missing="codex is not installed")
    return Credential(found=True, source="Codex's sign-in", who=str(tokens.get("account_id") or "codex"), where=codex)


class Server:
    """Codex's app-server, for as long as it is asked."""

    def __init__(self, codex):
        try:
            self.proc = subprocess.Popen([codex, "-s", "read-only", "-a", "on-request", "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            raise Failed("codex could not be started") from None
        self.pending = b""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.proc.kill()
        self.proc.wait()

    def tell(self, message):
        try:
            self.proc.stdin.write((json.dumps(message) + "\n").encode())
            self.proc.stdin.flush()
        except OSError:
            raise Failed("codex ended before it answered") from None

    def ask(self, request_id, method, params=None):
        """One request, its answer; Failed when it has none in time. The
        lines are split here: a notification can come in the same write as
        an answer."""
        self.tell({"id": request_id, "method": method, "params": params or {}})
        fd, deadline = self.proc.stdout.fileno(), time.monotonic() + WAIT
        while time.monotonic() < deadline:
            while b"\n" in self.pending:
                line, self.pending = self.pending.split(b"\n", 1)
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict) and message.get("id") == request_id:
                    return message
            if not select.select([fd], [], [], 0.25)[0]:
                if self.proc.poll() is not None:
                    raise Failed("codex ended before it answered")
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                raise Failed("codex ended before it answered")
            self.pending += chunk
        raise Failed("codex did not answer", "unreachable")


def span(minutes):
    if minutes >= 28 * 24 * 60:
        return "monthly"
    if minutes >= 24 * 60:
        return "weekly"
    return "session" if minutes > 0 else ""


def answer_of(result):
    """The plan's name and its windows: every bucket of the newer answer
    (the plan's own first, then a model's), else the one of the older."""
    buckets = result.get("rateLimitsByLimitId")
    buckets = [(str(k), v) for k, v in buckets.items() if isinstance(v, dict)] if isinstance(buckets, dict) else []
    buckets.sort(key=lambda b: b[0] != "codex")
    if not buckets and isinstance(result.get("rateLimits"), dict):
        buckets = [("codex", result["rateLimits"])]
    limits = []
    for limit_id, bucket in buckets:
        general = limit_id == "codex" or (len(buckets) == 1 and not bucket.get("limitName"))
        name = str(bucket.get("limitName") or limit_id).strip()
        for window in (bucket.get("primary"), bucket.get("secondary")):
            used = None if not isinstance(window, dict) or isinstance(window.get("usedPercent"), str) else percent(window.get("usedPercent"))
            if used is None:
                continue
            minutes = int(number(window.get("windowDurationMins")) or 0)
            if general:
                label = {10080: "Weekly", 300: "Session (5h)"}.get(minutes) or (f"{minutes // 60}h window" if minutes and minutes % 60 == 0 else f"{minutes}m window" if minutes else "Limit")
            else:
                label = f"{name} {span(minutes)}".strip()
            if not any(l.label == label for l in limits):
                limits.append(Limit(label, used, moment(window.get("resetsAt")), length=minutes * 60))
    if not limits:
        raise Failed("no limits in codex's answer")
    plan = next((str(b.get("planType")) for _, b in buckets if b.get("planType")), "")
    return Answer(limits, PLANS.get(plan, plan.replace("_", " ").capitalize()))


def expired(error):
    msg = str(error.get("message") or "").lower()
    return any(k in msg for k in ("401", "unauthorized", "token_expired", "expired"))


def ask(credential):
    with Server(credential.where) as codex:
        codex.ask(1, "initialize", {"clientInfo": {"name": "usage-widget", "version": "1"}})
        codex.tell({"method": "initialized", "params": {}})
        answer = codex.ask(2, "account/rateLimits/read")
        if isinstance(answer.get("error"), dict) and expired(answer["error"]):
            # rateLimits/read does not refresh an expired OAuth token on its own.
            codex.ask(3, "account/read", {"refreshToken": True})
            answer = codex.ask(4, "account/rateLimits/read")
    error = answer.get("error")
    if isinstance(error, dict):
        raw = str(error.get("message") or "")
        if expired(error):
            raise Failed("ChatGPT token expired: codex login", "refused")
        said = raw[:120]
        raise Failed("not signed in with ChatGPT: codex login", "none") if "auth" in raw.lower() else Failed(said or "codex refused")
    return answer_of(answer.get("result") if isinstance(answer.get("result"), dict) else {})


if __name__ == "__main__":
    main(sys.modules[__name__])
