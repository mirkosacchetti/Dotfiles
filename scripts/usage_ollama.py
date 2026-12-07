#!/usr/bin/python3
"""Ollama Cloud: the account's plan and its credits.

Configured: there is an API key: the one pi, omp or opencode signed in
with.

Subscribed: ollama.com, asked with that key, says what is left
(/api/balance: of the credits the plan includes each month, in dollars,
and of those bought apart; or, on an older plan, of its session and its
week), the dollars spent in the period (/api/usage) and the plan's name
(/api/me). The percent is of the budget: the allowance and the credits
bought.
"""

import sys

# no __pycache__ beside the scripts
sys.dont_write_bytecode = True

from usage_lib import Answer, Credential, Failed, Limit, fetch, main, moment, number, percent, seconds_between, stored_key

ID = "ollama"
NAME = "Ollama Cloud"
# ten requests a minute are allowed, one a minute is asked for
TTL = 60
API = "https://ollama.com/api"


def credential():
    key, source = stored_key("ollama-cloud")
    if not key:
        return Credential(missing="no key: sign in with pi, omp or opencode")
    return Credential(found=True, source=source, token=key)


def spent_since(key, start):
    """The dollars spent from `start` (ISO) on, from the daily history; None
    when it cannot be asked. The day the period began counts whole."""
    try:
        history = fetch(f"{API}/usage?range=30d", key)
    except Failed:
        return None
    buckets = history.get("buckets") if isinstance(history, dict) else None
    buckets = [b for b in buckets or [] if isinstance(b, dict) and str(b.get("from") or "")[:10] >= start[:10]]
    return sum(number(b.get("usage_usd")) or 0 for b in buckets)


def limits_of(balance, key):
    included = balance.get("included") if isinstance(balance.get("included"), dict) else {}
    out = []
    # an older plan: a session and a week, each with what is left of it
    for name, label, length in (("session", "Session (5h)", 5 * 3600), ("weekly", "Weekly", 7 * 86400)):
        window = included.get(name) if isinstance(included.get(name), dict) else {}
        left = percent(window.get("remaining_percent"))
        if left is not None:
            out.append(Limit(label, 100 - left, moment(window.get("resets_at")), length=length))
    # a current plan: credits each month, in dollars; the budget is the
    # plan's allowance and the credits bought apart, so what is spent counts
    # against all the money there is for the month
    left, allowance = number(included.get("balance_usd")), number(included.get("allowance_usd"))
    if left is not None and allowance:
        period = included.get("period") if isinstance(included.get("period"), dict) else {}
        bought = number(balance["purchased"].get("balance_usd")) if isinstance(balance.get("purchased"), dict) else None
        used = spent_since(key, str(period.get("from") or ""))
        if used is None:
            used = max(0.0, allowance - left)
        budget = max(allowance, used) + (bought or 0)
        out.append(
            Limit(
                "Budget",
                min(100.0, 100 * used / budget),
                moment(period.get("until")),
                used=f"${used:,.2f} of ${budget:,.2f}",
                note=f"${bought:,.2f} bought left" if bought else "",
                length=seconds_between(moment(period.get("from")), moment(period.get("until"))),
                amount=used,
                cap=budget,
            )
        )
    return out


def ask(credential):
    balance = fetch(f"{API}/balance", credential.token)
    limits = limits_of(balance if isinstance(balance, dict) else {}, credential.token)
    if not limits:
        raise Failed("no limits in the answer")
    try:
        me = fetch(f"{API}/me", credential.token, method="POST")
        plan = str(me.get("plan") or me.get("Plan") or "").strip()[:32].capitalize() if isinstance(me, dict) else ""
    except Failed:
        plan = ""  # the plan last named stands
    return Answer(limits, plan)


if __name__ == "__main__":
    main(sys.modules[__name__])
