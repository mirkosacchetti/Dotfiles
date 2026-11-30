"""OpenAI via OpenCode: local token counts, not a ChatGPT allowance."""

import json
import subprocess
import time
from pathlib import Path

from usage_lib import Answer, Credential, Failed

ID = "openai"
NAME = "OpenAI"
TTL = 60


def api(path):
    try:
        raw = subprocess.check_output(["opencode", "api", "get", path], cwd=Path.home(),
                                      stderr=subprocess.DEVNULL, timeout=6)
        return json.loads(raw)["data"]
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        raise Failed("OpenCode did not answer", "unreachable") from None


def credential():
    # Integration metadata only; the bar doesn't need access to OAuth tokens.
    try:
        connections = api("/api/integration/openai")["connections"]
    except (Failed, TypeError, KeyError):
        return Credential(missing="OpenCode unavailable")
    if not any(c.get("method") == "oauth" for c in connections):
        return Credential(missing="no ChatGPT sign-in in OpenCode")
    return Credential(found=True, source="OpenCode", plan="ChatGPT", who="local-opencode-stats")


def ask(_):
    end = int(time.time() * 1000)
    stats = api(f"/api/experimental/session/stats?from={end - 86_400_000}&to={end}&tools=none")
    try:
        models = [m["tokens"] for m in stats["models"] if m["model"]["providerID"] == ID]
        inputs, outputs = (sum(m[k] for m in models) for k in ("input", "output"))
    except (KeyError, TypeError):
        raise Failed("OpenCode statistics unavailable") from None
    return Answer([], summary=f"{inputs:,} input · {outputs:,} output tokens", detail="OpenCode on this machine · last 24h · excludes cache")
