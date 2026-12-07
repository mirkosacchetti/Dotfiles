#!/usr/bin/python3
"""Antigravity: the Google plan the Antigravity CLI (agy) is signed in with.

Configured: agy is on this machine and has signed in with a Google account
(~/.config/antigravity/credential-user-scope; the token itself is in the
keyring, and is agy's). Nothing of the sign-in is read but whose it is.

Subscribed: agy keeps its token to itself, so the limits are asked of agy:
`agy -p /usage --output-format json`, which gives each group of models
(Gemini; Claude and GPT) with what is left of its week and of its 5 hours.
A group not used yet says no time to start again. The AI credits, when
there are some, come from `agy -p /credits`. agy signed in with a Gemini
API key has no plan: it exits with 2. Its log is not written (a run every
ten minutes would fill its folder). Starting agy is not free, so an answer
stands for some minutes.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

# no __pycache__ beside the scripts
sys.dont_write_bytecode = True

from usage_lib import Answer, Credential, Failed, Limit, main, moment, number, percent

ID = "agy"
NAME = "Antigravity"
# an answer stands this long: asking starts a program
TTL = 300
# how long agy's answer is waited for
WAIT = 30
WINDOWS = {"weekly": ("Weekly", 7 * 86400), "5h": ("Session (5h)", 5 * 3600)}


def binary():
    """agy, where a shell would find it or where its installer puts it: the
    bar's own PATH is short."""
    home = Path.home()
    places = [home / ".local/bin", home / ".antigravity/bin"]
    return shutil.which("agy") or next((str(p / "agy") for p in places if (p / "agy").is_file()), "")


def credential():
    agy = binary()
    if not agy:
        return Credential(missing="agy is not installed")
    try:
        who = (Path.home() / ".config/antigravity/credential-user-scope").read_text().strip()
    except OSError:
        who = ""
    if not who:
        return Credential(missing="not signed in with Google: agy")
    return Credential(found=True, source="agy's sign-in", who=who, where=agy)


def run(agy, command):
    """One of agy's slash commands in print mode, its `data`."""
    try:
        done = subprocess.run(
            [agy, "--log-file", "/dev/null", "-p", command, "--output-format", "json"],
            cwd=Path.home(), stdin=subprocess.DEVNULL, capture_output=True, timeout=WAIT,
        )
    except subprocess.TimeoutExpired:
        raise Failed("agy did not answer", "unreachable") from None
    except OSError:
        raise Failed("agy could not be started") from None
    if done.returncode == 2:
        raise Failed("signed in with a Gemini API key, which has no plan", "none")
    try:
        body = json.loads(done.stdout)
    except ValueError:
        said = done.stderr.decode(errors="replace").strip().splitlines()
        raise Failed((said[-1][:120] if said else "") or f"agy ended with {done.returncode}") from None
    if not isinstance(body, dict) or body.get("status") != "SUCCESS":
        said = str(body.get("response") or body.get("error") or "") if isinstance(body, dict) else ""
        raise Failed("not signed in: agy", "none") if "log" in said.lower() and "in" in said.lower() else Failed(said[:120] or "agy refused")
    command = body.get("command") if isinstance(body.get("command"), dict) else {}
    return command.get("data") if isinstance(command.get("data"), dict) else {}


def group_name(name):
    """"Gemini Models" → "Gemini", "Claude and GPT models" → "Claude and GPT"."""
    name = str(name or "").strip()
    return name[: -len(" models")] if name.lower().endswith(" models") else name


def limits_of(data):
    """Every group's windows: what is used is what is not left. A time to
    start again in 1970 is none: the window has not begun."""
    limits = []
    for group in data.get("groups") if isinstance(data.get("groups"), list) else []:
        if not isinstance(group, dict):
            continue
        name = group_name(group.get("name"))
        for bucket in group.get("buckets") if isinstance(group.get("buckets"), list) else []:
            left = number(bucket.get("remaining_fraction")) if isinstance(bucket, dict) else None
            if left is None:
                continue
            window, length = WINDOWS.get(str(bucket.get("window")), (str(bucket.get("name") or "Limit"), 0))
            again = moment(bucket.get("reset_time"))
            if again and again.startswith("1970"):
                again = ""
            limits.append(Limit(f"{name} {window[0].lower()}{window[1:]}".strip(), percent(100 * (1 - left)), again, length=length))
    return limits


def ask(credential):
    limits = limits_of(run(credential.where, "/usage"))
    if not limits:
        raise Failed("no limits in agy's answer")
    try:
        credits = number(run(credential.where, "/credits").get("remaining_credits"))
    except Failed:
        credits = None
    return Answer(limits, summary=f"AI credits · {credits:g}" if credits else "")


if __name__ == "__main__":
    main(sys.modules[__name__])
