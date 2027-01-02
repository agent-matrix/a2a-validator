"""Offline observations for one approved MatrixLink specialist. Never opens a socket."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from importlib.util import find_spec

from app.validators import validate_agent_card, validate_message

VERSIONS = {("0.3.0", "matrixlink-http-sse"): "matrix.task.v1"}
DISCOVERY = {"/.well-known/agent-card.json", "/.well-known/agent.json"}
SCOPE = ("tenant_id", "run_id", "task_id", "attempt_id")
BINDING = (*SCOPE, "effect_key", "capability")
FIELDS = {
    *BINDING,
    "type",
    "trace_id",
    "parent_task_id",
    "plan_id",
    "plan_digest",
    "graph_id",
    "target_ref",
    "policy_ref",
    "budget_ref",
    "proof_ref",
    "deadline",
}


@dataclass(frozen=True)
class Approval:
    """Trusted local inputs. Never populate these from a remote card."""

    endpoint: str
    tenant_id: str
    agent_id: str
    skills: dict[str, str]
    risk_profile: str


def _check(condition, reason):
    if not condition:
        raise ValueError(reason)


def _string(value):
    return isinstance(value, str) and 0 < len(value) <= 512 and value.strip() == value


def _instant(value):
    _check(_string(value), "invalid instant")
    parsed = datetime.fromisoformat(value)
    _check(parsed.utcoffset() is not None, "timezone required")
    return parsed


def _discovery(card, approval, endpoint, path):
    _check(endpoint == approval.endpoint and path in DISCOVERY, "unapproved discovery")
    _check(isinstance(card, dict) and card.get("url") == endpoint, "endpoint mismatch")
    _check(not validate_agent_card(card), "invalid card")
    _check(approval.risk_profile in ("low", "medium", "high", "critical"), "unknown risk")
    mapped = set()
    for skill in card["skills"]:
        _check(isinstance(skill, dict) and _string(skill.get("id")), "invalid skill")
        if skill["id"] in approval.skills:
            mapped.add(approval.skills[skill["id"]])
    capabilities = card["capabilities"]
    extensions = capabilities.get("extensions", [])
    _check(
        isinstance(extensions, list) and all(isinstance(e, dict) for e in extensions),
        "invalid extensions",
    )
    matches = [e.get("params") for e in extensions if e.get("uri") == "urn:matrix:task"]
    _check(len(matches) <= 1, "ambiguous extensions")
    params = matches[0] if matches else {}
    _check(isinstance(params, dict), "invalid task profile")
    versions = params.get("versions", [])
    _check(isinstance(versions, list) and all(_string(v) for v in versions), "invalid versions")
    protocol, transport = card.get("protocolVersion"), params.get("transport")
    _check(protocol is None or _string(protocol), "invalid protocol")
    _check(transport is None or _string(transport), "invalid transport")
    return {
        "discovery": path,
        "protocol": protocol,
        "versions": list(versions),
        "transport": transport,
        "sdk_installed": find_spec("a2a") is not None,
        "agent_card": {
            "agent_id": approval.agent_id,
            "name": card["name"],
            "version": card["version"],
            "risk_profile": approval.risk_profile,
            "capabilities": sorted(mapped),
            "protocols": [protocol] if protocol else [],
        },
        "text": False,
        "delegation": False,
    }


def _receipt(row, task, state):
    _check(
        isinstance(row, dict) and set(row) == {*BINDING, "state", "usage", "artifact_refs"},
        "receipt shape",
    )
    _check(all(row[k] == task[k] for k in BINDING) and row["state"] == state, "receipt binding")
    usage = row["usage"]
    _check(
        isinstance(usage, dict)
        and set(usage) == {"units"}
        and type(usage["units"]) is int
        and usage["units"] == (0 if state == "accepted" else 1),
        "usage mismatch",
    )
    artifacts = row["artifact_refs"]
    _check(
        isinstance(artifacts, list)
        and len(artifacts) == (0 if state == "accepted" else 1)
        and all(_string(ref) for ref in artifacts),
        "artifact mismatch",
    )


def _stream(frames, task, deadline, now):
    _check(isinstance(frames, list) and len(frames) <= 32, "stream budget exceeded")
    seen = {}
    states = ["task.accepted", "task.completed"]
    previous = None
    for frame in frames:
        _check(isinstance(frame, dict) and set(frame) == {"event", "id", "data"}, "invalid frame")
        data = frame["data"]
        _check(
            isinstance(data, dict)
            and set(data) == {*SCOPE, "sequence", "type", "occurred_at", "event_id", "payload_ref"},
            "event shape",
        )
        _check(all(data[k] == task[k] for k in SCOPE), "event scope mismatch")
        _check(
            _string(frame["id"])
            and frame["id"] == data["event_id"]
            and _string(data["payload_ref"]),
            "event binding",
        )
        _check(type(data["sequence"]) is int, "invalid sequence")
        if frame["id"] in seen:
            _check(seen[frame["id"]] == frame, "conflicting replay")
            continue
        index = len(seen)
        _check(index < len(states) and data["sequence"] == index + 1, "gap or extra event")
        _check(frame["event"] == data["type"] == states[index], "unexpected state")
        instant = _instant(data["occurred_at"])
        _check(instant < deadline and instant <= now, "event outside time window")
        _check(previous is None or instant >= previous, "reversed event clock")
        previous = instant
        seen[frame["id"]] = frame
    _check(len(seen) == 2, "incomplete stream")
    return list(seen)


def replay(
    *,
    approval: Approval,
    endpoint: str,
    discovery: str,
    card: dict,
    now: datetime,
    text=None,
    task=None,
    accepted=None,
    frames=None,
    result=None,
) -> dict:
    """Check a captured exchange. A stream is never the authoritative final receipt."""
    report = _discovery(card, approval, endpoint, discovery)
    if text is not None:
        _check(
            isinstance(text, dict)
            and text.get("kind") == "message"
            and not validate_message(text)
            and all(
                isinstance(p, dict) and p.get("kind") == "text" and _string(p.get("text"))
                for p in text["parts"]
            ),
            "invalid text",
        )
        report["text"] = True
    if all(value is None for value in (task, accepted, frames, result)):
        return report
    version = VERSIONS.get((report["protocol"], report["transport"]))
    _check(
        version and version in report["versions"] and card["capabilities"].get("streaming") is True,
        "unsupported delegation profile",
    )
    _check(
        isinstance(task, dict) and set(task) == FIELDS and task["type"] == version,
        "invalid data part",
    )
    _check(all(_string(task[key]) for key in FIELDS - {"parent_task_id"}), "missing reference")
    parent = task["parent_task_id"]
    _check(parent is None or (_string(parent) and parent != task["task_id"]), "invalid parent")
    _check(
        task["tenant_id"] == approval.tenant_id
        and task["capability"] in report["agent_card"]["capabilities"],
        "unapproved scope",
    )
    deadline = _instant(task["deadline"])
    _check(now.utcoffset() is not None and now < deadline, "expired or invalid clock")
    _receipt(accepted, task, "accepted")
    events = _stream(frames, task, deadline, now)
    _receipt(result, task, "completed")
    report.update(
        delegation=True,
        capability=task["capability"],
        event_ids=events,
        receipt=deepcopy(accepted),
        final=deepcopy(result),
        valid_until=task["deadline"],
    )
    return report
