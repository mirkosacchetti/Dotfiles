"""What every usage collector shares: the structures a provider is described
with, the one way a provider is asked, the request, and the cache.

A provider is a module beside this one, `usage_NAME.py`, that keeps only
what is its own:

    ID, NAME                 its name here and in the card
    credential() -> Credential
                             how it is set up on this machine: read from
                             the files, never from the environment,
                             nothing asked
    ask(credential) -> Answer
                             what its service says of the subscription
                             behind that credential; Failed when it says
                             nothing of use

`collect(provider)` does the rest the same way for all of them, and gives a
Record. Two questions are kept apart in it:

    configured   there is a credential for it on this machine
    subscribed   and a subscription behind it: its service gave limits (now,
                 or the last time it answered), or its plan is known

Only a subscribed provider is shown. A credential with no subscription
behind it (a key that pays by the token, a plan that ended) is configured
and not subscribed; so is one never yet answered whose plan nothing names.

No provider is asked twice within ten minutes (ASK_EVERY), whether it
answered, refused or failed: until then what it last said stands.

Beside the last good answer of each sign-in its samples are kept: at each
good answer, no more than one in five minutes, when it was and what each
limit was at (its percent, when it starts again, and its amounts when its
service gives them); eight days of them, what the card's pace is measured
on.
"""

import hashlib
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# the most of an answer that is read: a usage answer is a few kilobytes
BODY_LIMIT = 1 << 20
# a provider is asked at most this often (seconds), after a failure too
ASK_EVERY = 10 * 60
# a provider that says "ask later" (429) about numbers this recent: they
# still describe the account
CURRENT_ENOUGH = 15 * 60
# a sample of the limits at most this often (seconds), and kept this long
SAMPLE_EVERY = 5 * 60
SAMPLES_KEPT = 8 * 86400


# ---- the structures -----------------------------------------------------------


@dataclass
class Limit:
    """One allowance of a subscription: a window (a session, a week, a
    month) or a sum of credits."""

    label: str
    # what is used of it, 0 to 100
    percent: float
    # when it starts again, as the service says it (ISO, UTC); "" when it
    # says nothing, or when that time has passed
    resets_at: str = ""
    # the amounts, in words, when the service gives them ("$12.00 of $300")
    used: str = ""
    # what else is known of the period (the tokens spent)
    note: str = ""
    # how long its window is (seconds), when its collector knows; 0 when
    # not, or when it has none
    length: int = 0
    # the amounts as numbers, when the service gives both, in one unit (a
    # currency's, a count): what is spent, and the cap it is spent against
    # (more than 0). None when it does not: the percent is all there is
    amount: float | None = None
    cap: float | None = None


@dataclass
class Credential:
    """How a provider is set up on this machine."""

    # there is one
    found: bool = False
    # where: a program's own sign-in, or the key it keeps
    source: str = ""
    # with none: what would set one up
    missing: str = ""
    # what the service is asked with. Never printed, never kept
    token: str = field(default="", repr=False)
    # who it signs in as, when the files say (else the token stands for
    # it): another sign-in never shows this one's numbers
    who: str = ""
    # why it cannot be used now though it is there (a token its own program
    # renews when it runs); "" when it can
    paused: str = ""
    # the plan, when the machine's own files name it
    plan: str = ""
    # where it is used, for a provider with more than one place (a host, a
    # program)
    where: str = ""


@dataclass
class Answer:
    """What a provider's service says of a subscription."""

    limits: list
    # the plan as the service names it; "" when it names none
    plan: str = ""
    # A reading without a known cap must not be drawn as a percentage.
    summary: str = ""
    detail: str = ""


@dataclass
class Record:
    """A provider as a collector gives it: the same for every provider."""

    id: str
    name: str
    configured: bool = False
    source: str = ""
    plan: str = ""
    limits: list = field(default_factory=list)
    # "" when all is well; else why the limits are not this moment's, or
    # why there are none
    status: str = ""
    # the limits are the last known, kept past a check that failed
    stale: bool = False
    # when the limits were measured (seconds since 1970; 0 when never)
    fetched: int = 0
    # the samples kept of this sign-in, oldest first (see `sample`)
    samples: list = field(default_factory=list, repr=False)
    summary: str = ""
    detail: str = ""

    @property
    def subscribed(self):
        return self.configured and bool(self.limits or self.plan)


class Failed(Exception):
    """A provider that could not be asked: why, in words, and of which
    kind: `none` (no subscription behind the credential: nothing to show,
    and nothing kept shown), `paused` (the credential cannot be used now),
    `refused` (the service turned it down), `limited` (asked too often),
    `unreachable` (no answer at all), or any other answer that is no use."""

    def __init__(self, why, kind=""):
        super().__init__(why)
        self.kind = kind


# ---- asking a provider --------------------------------------------------------


def collect(provider, force=False):
    """A provider's Record: its credential read, and its service asked
    unless it was within ASK_EVERY (`force` asks anyway): then its last
    answer stands, or its last failure is said again. A check that fails
    leaves the last answer, stale, with why; unless it only said "later"
    about numbers still recent, or said there is no subscription, which
    takes the kept ones with it."""
    credential = provider.credential()
    record = Record(provider.ID, provider.NAME, credential.found, credential.source, credential.plan)
    if not credential.found:
        record.status = credential.missing or "not set up"
        return record
    cache = _Cache(provider.ID, credential.who or credential.token)
    kept = cache.read()
    # how old the kept answer is; with none, older than any
    age = time.time() - kept["fetched"] if kept else float("inf")
    record.samples = cache.samples()
    failure = None if force else cache.failure()
    if kept and not force and not failure and 0 <= age < ASK_EVERY:
        return _with(record, kept)
    try:
        if credential.paused:
            raise Failed(credential.paused, "paused")
        if failure:
            raise failure
        answer = provider.ask(credential)
    except Failed as why:
        if why is not failure and why.kind != "paused":
            cache.write_failure(why)
        if why.kind == "none":
            cache.forget()
            record.plan, record.status, record.samples = "", str(why), []
        elif not kept:
            record.status = str(why)
        elif why.kind == "limited" and 0 <= age < CURRENT_ENOUGH:
            _with(record, kept)
        else:
            _with(record, kept)
            record.stale, record.status = True, str(why)
        return record
    now = {"fetched": int(time.time()), "plan": answer.plan or (kept or {}).get("plan", ""), "limits": [asdict(l) for l in answer.limits],
           "summary": answer.summary, "detail": answer.detail}
    cache.write(now)
    cache.clear_failure()
    record.samples = cache.add_sample(now["fetched"], answer.limits)
    return _with(record, now)


def _with(record, kept):
    record.limits = [Limit(**l) for l in kept["limits"]]
    record.plan = kept.get("plan") or record.plan
    record.fetched = kept["fetched"]
    record.summary, record.detail = kept.get("summary", ""), kept.get("detail", "")
    return record


def described(record):
    """A record as it is printed: all but its samples, and whether it is
    subscribed."""
    out = {**asdict(record), "subscribed": record.subscribed}
    del out["samples"]
    return out


def main(provider):
    """A collector run alone: its record, printed."""
    record = collect(provider, "--force" in sys.argv)
    print(json.dumps(described(record), indent=1, ensure_ascii=False))


# ---- the samples --------------------------------------------------------------


def sample(at, limits):
    """The limits at a moment, as a sample: {"at": seconds since 1970,
    "limits": {label: [percent, resets_at]}}, and the amount spent and the
    cap after them ([percent, resets_at, amount, cap]) when they are
    known."""
    return {"at": int(at), "limits": {l.label: [float(l.percent), l.resets_at] + amounts(l.amount, l.cap) for l in limits}}


def amounts(amount=None, cap=None):
    """What is spent and the cap, as a sample keeps them: [amount, cap]
    when both are numbers, the amount not below 0 and the cap above it;
    [] otherwise."""
    amount, cap = number(amount), number(cap)
    return [amount, cap] if amount is not None and amount >= 0 and cap is not None and cap > 0 else []


def valid_sample(kept):
    """A kept sample as `sample` makes it, or None when it is not one; a
    limit whose amounts are not numbers keeps its percent alone."""
    if not isinstance(kept, dict) or not isinstance(kept.get("limits"), dict):
        return None
    at = number(kept.get("at"))
    limits = {}
    for label, value in kept["limits"].items():
        if isinstance(value, list) and len(value) in (2, 4) and isinstance(value[1], str) and percent(value[0]) is not None:
            limits[str(label)] = [percent(value[0]), value[1]] + amounts(*value[2:])
    return None if at is None else {"at": int(at), "limits": limits}


# ---- the cache ----------------------------------------------------------------


def cache_dir():
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "lintel" / "usage"


class _Cache:
    """The last good answer of one sign-in to one provider, and its
    samples."""

    def __init__(self, provider_id, who):
        digest = hashlib.sha256(str(who).encode("utf-8", "surrogatepass")).hexdigest()[:16]
        self.path = cache_dir() / f"{provider_id}-{digest}.json"
        self.samples_path = cache_dir() / f"{provider_id}-{digest}.samples.json"
        self.failure_path = cache_dir() / f"{provider_id}-{digest}.failure.json"

    def read(self):
        """The kept answer as it reads now, or None: a window whose time to
        start again has passed is untouched, not unknown: at 0, with no
        time."""
        kept = read_json(self.path)
        if not isinstance(kept, dict):
            return None
        try:
            limits = [Limit(**l) for l in kept["limits"]]
            fetched = int(kept["fetched"])
        except (TypeError, KeyError, ValueError):
            return None
        now = datetime.now(timezone.utc)
        for limit in limits:
            if limit.resets_at and datetime.fromisoformat(limit.resets_at) <= now:
                limit.percent, limit.resets_at, limit.used, limit.note = 0.0, "", "", ""
                limit.amount = None if limit.amount is None else 0.0
        return {"fetched": fetched, "plan": str(kept.get("plan") or ""), "limits": [asdict(l) for l in limits],
                "summary": str(kept.get("summary") or ""), "detail": str(kept.get("detail") or "")}

    def write(self, answer):
        _write_private(self.path, answer)  # failed: the next opening asks again

    def failure(self):
        """The failure of an ask within ASK_EVERY, or None."""
        kept = read_json(self.failure_path)
        at = number(kept.get("at")) if isinstance(kept, dict) else None
        if at is None or not 0 <= time.time() - at < ASK_EVERY:
            return None
        return Failed(str(kept.get("why") or ""), str(kept.get("kind") or ""))

    def write_failure(self, why):
        _write_private(self.failure_path, {"at": int(time.time()), "why": str(why), "kind": why.kind})

    def clear_failure(self):
        self.failure_path.unlink(missing_ok=True)

    def samples(self):
        """The samples kept, oldest first; none when there are none."""
        kept = read_json(self.samples_path)
        samples = [valid_sample(s) for s in kept] if isinstance(kept, list) else []
        return sorted((s for s in samples if s), key=lambda s: s["at"])

    def add_sample(self, at, limits):
        """The samples with the limits measured at `at` among them, unless
        the last was taken less than SAMPLE_EVERY before; those older than
        SAMPLES_KEPT dropped."""
        samples = self.samples()
        if samples and at - samples[-1]["at"] < SAMPLE_EVERY:
            return samples
        samples = [s for s in samples if s["at"] > at - SAMPLES_KEPT] + [sample(at, limits)]
        _write_private(self.samples_path, samples)  # failed: one sample less
        return samples

    def forget(self):
        for path in (self.path, self.samples_path):
            try:
                path.unlink()
            except OSError:
                pass


def _write_private(path, value):
    """`value` as JSON in `path`, readable by its owner alone, written whole
    or not at all."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = path.with_suffix(".tmp")
        tmp.touch(mode=0o600)
        tmp.write_text(json.dumps(value), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


# ---- the request --------------------------------------------------------------


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    # a redirect would carry the credential to whatever host it names: it is
    # answered as the 3xx it is
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(_NoRedirects())


def fetch(url, token, headers=None, method="GET", timeout=10, bearer=True):
    """The JSON a provider answers to its credential (a bearer, or the
    token as it is where a provider wants that); Failed otherwise. The
    credential goes to `url` and nowhere else."""
    headers = {"Authorization": ("Bearer " if bearer else "") + token, "Accept": "application/json", "User-Agent": "usage-widget", **(headers or {})}
    try:
        request = urllib.request.Request(url, method=method, headers=headers)
        with _opener.open(request, timeout=timeout) as answer:
            body = answer.read(BODY_LIMIT + 1)
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise Failed("sign-in refused", "refused") from None
        if error.code == 429:
            raise Failed("asked too often, later", "limited") from None
        raise Failed(f"answered {error.code}") from None
    except OSError:
        raise Failed("not reachable", "unreachable") from None
    except (http.client.HTTPException, ValueError):
        # an answer cut short or garbled on the way, or an address that is
        # none: no use, and no reason to think nothing is there
        raise Failed("answer not understood") from None
    if len(body) > BODY_LIMIT:
        raise Failed("answer not understood")
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        raise Failed("answer not understood") from None


# ---- reading what is not ours -------------------------------------------------


def read_json(path):
    """A JSON file's content; None when it is not there or is not JSON
    (nested deeper than the parser goes, too)."""
    try:
        return json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None


def stored_key(*providers):
    """The key pi, omp or opencode keep for one of these providers, the
    first there is, and whose it is ("pi's key"); ("", "") when none. A
    literal key only: `$VAR` and `!command` are for who wrote them."""
    home = Path.home()
    for owner, path in (("pi", ".pi/agent/auth.json"), ("omp", ".omp/agent/auth.json"), ("opencode", ".local/share/opencode/auth.json")):
        auth = read_json(home / path)
        for provider in providers:
            entry = auth.get(provider) if isinstance(auth, dict) else None
            key = str(entry.get("key") or "").strip() if isinstance(entry, dict) else ""
            if key and not key.startswith(("!", "$")):
                return key, f"{owner}'s key"
    return "", ""


def number(value):
    """A finite number, or None: from a number, or text that is one (with
    or without a `%`); a bool, a NaN and anything else are none."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip().rstrip("%"))
        except ValueError:
            return None
    if not isinstance(value, (int, float)) or value != value or value in (float("inf"), float("-inf")):
        return None
    try:
        return float(value)
    except OverflowError:  # an integer beyond a float
        return None


def percent(value):
    """What is used of an allowance, kept between 0 and 100; None when the
    value is no number: a false 0% would read as untouched."""
    n = number(value)
    return None if n is None else max(0.0, min(100.0, n))


def moment(value):
    """When a window starts again, as the provider says it: an ISO time, or
    seconds or milliseconds since 1970; an ISO time in UTC, or ""."""
    if value is None or isinstance(value, bool):
        return ""
    raw = str(value).strip()
    try:
        if raw.replace(".", "", 1).isdigit():
            stamp = float(raw)
            at = datetime.fromtimestamp(stamp / 1000 if stamp > 1e11 else stamp, timezone.utc)
        else:
            at = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return ""
    return at.astimezone(timezone.utc).isoformat()


def seconds_between(start, end):
    """How long from one ISO time `moment` gives to another, in seconds; 0
    when either is none, or the end is not after the start."""
    if not start or not end:
        return 0
    return max(0, int((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()))
