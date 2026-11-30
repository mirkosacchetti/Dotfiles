#!/usr/bin/python3
"""Z.ai: a GLM Coding Plan (or Zhipu's, the same service in China).

Configured: there is an API key: the one pi, omp or opencode keep, for
Z.ai or for Zhipu.

Subscribed: the plan's monitor endpoint, asked with that key, gives the
plan's level and what is used of its 5-hour session and of its week. A
key that pays by the token has no Coding Plan behind it: the endpoint
says so, and there is nothing to show.
"""

import sys

# no __pycache__ beside the scripts
sys.dont_write_bytecode = True

from usage_lib import Answer, Credential, Failed, Limit, fetch, main, moment, percent, stored_key

ID = "zai"
NAME = "Z.ai"
TTL = 60
HOSTS = {"zai": "https://api.z.ai", "zhipu": "https://open.bigmodel.cn"}
PATH = "/api/monitor/usage/quota/limit"
# authentication failed, no credential, token expired, a second factor
# wanted: said in the answer's body, under a 200
REFUSED = {"1000", "1001", "1003", "1005"}
# a window is tagged by its unit and how many of it: its label, its length
WINDOWS = {(3, 5): ("Session (5h)", 5 * 3600), (6, 1): ("Weekly", 7 * 86400)}


def credential():
    for providers, host in ((("zai", "zai-coding-plan"), "zai"), (("zhipu", "zhipuai", "zhipuai-coding-plan"), "zhipu")):
        key, source = stored_key(*providers)
        if key:
            return Credential(found=True, source=source, token=key, where=HOSTS[host])
    return Credential(missing="no key: sign in with pi, omp or opencode")


def answer_of(body):
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("limits"), list):
        said = str(body.get("msg") or "").strip()[:120] if isinstance(body, dict) else ""
        if isinstance(body, dict) and str(body.get("code") or "").strip() in REFUSED:
            raise Failed("key refused", "refused")
        if "coding plan" in said.lower():
            raise Failed("no coding plan on this key", "none")
        raise Failed(said or "no limits in the answer")
    limits = []
    for item in data["limits"]:
        if not isinstance(item, dict) or item.get("type") not in ("CREDIT_LIMIT", "TOKENS_LIMIT"):
            continue
        try:
            label, length = WINDOWS.get((item.get("unit"), item.get("number")), ("", 0))
        except TypeError:
            label, length = "", 0
        used = None if isinstance(item.get("percentage"), str) else percent(item.get("percentage"))
        if label and used is not None:
            limits.append(Limit(label, used, moment(item.get("nextResetTime")), length=length))
    if not limits:
        raise Failed("no limits in the answer")
    return Answer(limits, str(data.get("level") or "").strip()[:32].capitalize())


def ask(credential):
    # this endpoint takes the key as it is, with no `Bearer`
    headers = {"Accept-Language": "en-US,en", "Content-Type": "application/json"}
    return answer_of(fetch(credential.where + PATH, credential.token, headers, timeout=15, bearer=False))


if __name__ == "__main__":
    main(sys.modules[__name__])
