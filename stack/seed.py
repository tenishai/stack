"""Asking the room for an agent from inside its pod (`agents:` in the stack file).

The room's API is reached the way the room reaches itself, over localhost in
its own pod, with the Python its image carries: no port-forward, no token and
no client library the installer would have to carry. Each call is one
`kubectl exec` whose last line is JSON this module reads back. The words a
person sees on the run page are made here from the room's own answers, which
are plain sentences already (its refusals name what to change).
"""

from __future__ import annotations

import json
import shlex
from dataclasses import dataclass, field

from stack.model import SeedAgent

# One script for both calls: `create <base> <json>` posts the agent and prints
# {"code": <http status>, "body": <what the room answered>}; `status <base>
# <name>` reads the agent and prints the same shape. A connection refused or a
# body that is not JSON is reported in the same envelope, never a traceback.
_SCRIPT = """
import json, sys, urllib.request, urllib.error
verb, base, arg = sys.argv[1], sys.argv[2].rstrip("/"), sys.argv[3]
if verb == "create":
    req = urllib.request.Request(base + "/api/agents", data=arg.encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
else:
    req = urllib.request.Request(base + "/api/agents/" + arg)
try:
    with urllib.request.urlopen(req, timeout=30) as resp:
        code, raw = resp.status, resp.read()
except urllib.error.HTTPError as exc:
    code, raw = exc.code, exc.read()
except Exception as exc:
    code, raw = 0, json.dumps({"error": str(exc)}).encode()
try:
    body = json.loads(raw.decode() or "null")
except ValueError:
    body = {"error": raw.decode(errors="replace")[:300]}
print(json.dumps({"code": code, "body": body}))
"""

STEP_WORDS = {"done": "done", "running": "working", "failed": "failed", "skipped": "skipped", "waiting": "waiting"}


def create_command(base: str, agent: SeedAgent) -> list[str]:
    payload: dict = {"name": agent.name, "persona": agent.persona}
    if agent.model:
        payload["model"] = agent.model
    return ["python", "-c", _SCRIPT, "create", base, json.dumps(payload)]


def status_command(base: str, name: str) -> list[str]:
    return ["python", "-c", _SCRIPT, "status", base, name]


def _answer(name: str, out: str) -> tuple[int, object]:
    lines = [ln for ln in out.strip().splitlines() if ln.strip()]
    try:
        env = json.loads(lines[-1]) if lines else {}
        return int(env["code"]), env.get("body")
    except (ValueError, KeyError, TypeError):
        raise ValueError(f"the room's answer about {name} could not be read: {shlex.quote(out.strip()[-200:])}") from None


@dataclass
class Created:
    exists: bool = False       # the room already has an agent of this name
    refused: str = ""          # the room's own sentence, when it said no


def read_create(name: str, out: str) -> Created:
    """What the room said to the ask. 201 is made; 409 with the name taken is
    left as it is (a rerun); anything else is the room's refusal, in its words."""
    code, body = _answer(name, out)
    if code == 201:
        return Created()
    error = body.get("error", "") if isinstance(body, dict) else ""
    if code == 409 and "name taken" in error:
        return Created(exists=True)
    return Created(refused=error or f"the room answered {code}")


@dataclass
class Status:
    status: str                                  # the room's status word for the agent
    steps: list[tuple[str, str]] = field(default_factory=list)   # (label, status) in the room's order
    doing: str = ""                              # the label of the step running now, if one is
    failure: str = ""                            # the failed step and its error, when failed


def read_status(name: str, out: str) -> Status:
    code, body = _answer(name, out)
    if code != 200 or not isinstance(body, dict):
        raise ValueError(f"the room could not say how the agent {name} is doing ({code})")
    steps = [(s.get("label") or s.get("name", ""), s.get("status", "")) for s in body.get("steps") or []]
    doing = next((label for label, status in steps if status == "running"), "")
    failed = [(label, s.get("error") or "") for (label, _), s in zip(steps, body.get("steps") or [])
              if s.get("status") == "failed"]
    failure = "; ".join(f"{label}: {error}" if error else label for label, error in failed)
    return Status(status=str(body.get("status", "")), steps=steps, doing=doing, failure=failure)
