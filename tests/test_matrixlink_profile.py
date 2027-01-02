"""Offline profile and optional real client/OS adapters. No live probes."""

import copy
import json
from datetime import datetime
from pathlib import Path

import pytest

from app.services.matrixlink_profile import Approval, replay
from app.validators import validate_agent_card

CARD_PATH = "/.well-known/agent-card.json"
ENDPOINT = "https://specialist.invalid"
TENANT = "tenant-test"
APPROVAL = Approval(ENDPOINT, TENANT, "synthetic-hello", {"hello": "mcp.hello.read"}, "low")


@pytest.fixture
def sample():
    doc = json.loads((Path(__file__).parent / "fixtures/matrixlink_v1.json").read_text())
    doc["frames"] = doc.pop("stream")
    doc.update(
        approval=APPROVAL,
        endpoint=ENDPOINT,
        discovery=CARD_PATH,
        now=datetime.fromisoformat("2030-01-01T00:00:05Z"),
    )
    return doc


def test_discovery_and_text_are_independent(sample):
    only = {k: sample[k] for k in ("approval", "endpoint", "discovery", "card", "now")}
    assert not replay(**only)["text"]
    only["card"]["capabilities"] = {}
    only["discovery"] = "/.well-known/agent.json"
    report = replay(**only, text=sample["text"])
    assert report["text"] and not report["delegation"] and isinstance(report["sdk_installed"], bool)
    assert report["agent_card"]["capabilities"] == ["mcp.hello.read"]
    with pytest.raises(ValueError, match="unsupported"):
        replay(**sample)


def test_card_lint_cannot_prove_delegation(sample):
    sample["card"]["protocolVersion"] = "9.0.0"
    assert not validate_agent_card(sample["card"])
    with pytest.raises(ValueError, match="unsupported"):
        replay(**sample)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda f: f.update(endpoint="https://other.invalid"),
        lambda f: f["card"].update(url="https://other.invalid"),
        lambda f: f["card"].update(capabilities="streaming"),
        lambda f: f["card"]["capabilities"].update(streaming=False),
        lambda f: f["card"]["capabilities"]["extensions"][0]["params"].update(
            versions=["matrix.task.v2"]
        ),
        lambda f: f["card"]["skills"][0].update(id="other"),
        lambda f: f["task"].pop("task_id"),
        lambda f: f["task"].update(tenant_id="other"),
        lambda f: f["task"].update(type="matrix.task.v2"),
        lambda f: f["task"].update(policy_ref=""),
        lambda f: f["task"].update(deadline="2030-01-01T00:00:05Z"),
        lambda f: f["task"].update(parent_task_id="s1"),
        lambda f: f["accepted"].update(task_id="s2"),
        lambda f: f["frames"].pop(),
        lambda f: f["frames"].reverse(),
        lambda f: f["frames"][1]["data"].update(sequence=3),
        lambda f: f["frames"][1]["data"].update(occurred_at="2030-01-01T00:00:00Z"),
        lambda f: f["frames"][1]["data"].update(attempt_id="a2"),
        lambda f: f["frames"].append(dict(f["frames"][-1], event="task.failed")),
        lambda f: f.update(result=None),
        lambda f: f["result"].update(state="failed"),
        lambda f: f["result"].update(usage={"units": True}),
        lambda f: f["result"].update(artifact_refs=[]),
    ],
)
def test_no_pass_on_incomplete_or_conflicting_exchange(sample, mutate):
    mutate(sample)
    with pytest.raises(ValueError):
        replay(**sample)


def test_duplicate_is_idempotent(sample):
    expected = replay(**sample)
    sample["frames"] *= 2
    assert replay(**sample) == expected
    assert expected["delegation"] and expected["capability"] == "mcp.hello.read"
    assert expected["event_ids"] == ["event-1", "event-2"]


def test_os_card_mapping(sample):
    contracts = pytest.importorskip("matrix_os.contracts")
    card = replay(**sample)["agent_card"]
    assert contracts.validate("agent-card", card) == card


def test_matrixlink_disconnect_and_replay(sample, monkeypatch):
    httpx = pytest.importorskip("httpx")
    link = pytest.importorskip("matrixlink.a2a")
    sends = []
    reads = []

    def endpoint(request):
        assert request.url.host == "specialist.invalid"
        assert request.headers[link.TENANT_HEADER] == TENANT
        if request.method == "POST":
            assert request.url.path == "/message/send"
            msg = json.loads(request.content)
            if msg["parts"][0]["kind"] == "text":
                return httpx.Response(200, json=sample["text"])
            assert msg == {"role": "user", "parts": [{"kind": "data", "data": sample["task"]}]}
            sends.append(msg)
            return httpx.Response(200, json=sample["accepted"])
        assert request.method == "GET" and request.url.path == "/message/stream"
        assert request.url.params["taskId"] == sample["task"]["task_id"]
        # First connection ends after acceptance. The next replays the prefix.
        history = sample["frames"] if reads else sample["frames"][:1]
        reads.append(request.url)
        body = "".join(
            f"id: {f['id']}\nevent: {f['event']}\ndata: {json.dumps(f['data'])}\n\n"
            for f in history
        )
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    factory = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: factory(transport=httpx.MockTransport(endpoint), trust_env=False, **kw),
    )
    client = link.A2AClient(service_token="fixture")
    text = client.send_text(ENDPOINT, "Hello", tenant=TENANT)
    receipt = client.send_message(ENDPOINT, sample["task"], tenant=TENANT)

    def observe():
        return list(client.stream(ENDPOINT, sample["task"]["task_id"], tenant=TENANT))

    first = observe()
    with pytest.raises(ValueError, match="incomplete"):
        replay(**dict(sample, frames=first))
    after = observe()
    result = copy.deepcopy(sample["result"])
    report = replay(
        **dict(sample, text=text, accepted=receipt, frames=first + after, result=result)
    )
    assert len(sends) == 1 and len(reads) == 2
    assert report["receipt"] == receipt and report["final"] == result
    assert report["final"]["artifact_refs"] == ["fixture://hello/response"]
    assert report == replay(**sample)


def test_observation_is_a_snapshot(sample):
    report = replay(**sample)
    sample["result"]["artifact_refs"].clear()
    assert report["final"]["artifact_refs"] == ["fixture://hello/response"]
