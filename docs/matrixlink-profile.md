# Offline MatrixLink profile

`app.services.matrixlink_profile.replay` validates supplied observations only.
No web route or live probe is added. Supply an operator-approved endpoint,
tenant, local agent ID, skill mapping and risk profile separately. Do not
derive these from a response. Both the capture address and advertised URL
must match the approved endpoint. The fixture host is deliberately invalid.

## What a pass covers

- Discovery accepts the agent-card path and the legacy agent.json alias.
  It records the advertised versions, transport, optional SDK package
  presence and a local OS card. Only mapped skill IDs become capabilities.
- Text compatibility checks an agent text reply independently. Neither a
  card nor a text reply implies delegation support.
- Delegation uses one explicitly negotiated local profile. Card protocol
  0.3.0, extension URI `urn:matrix:task`, transport `matrixlink-http-sse`,
  streaming enabled and version `matrix.task.v1` must match. This is a
  MatrixLink convention with a finite two-event transcript. Unsupported
  profiles stop before any fallback or version guessing.
- An accepted receipt, ordered task.accepted and task.completed frames,
  and a separately retrieved completed receipt must agree on task scope.
  Exact duplicate events are ignored, including on reconnect. A gap,
  conflicting duplicate or missing final receipt fails. One synthetic
  unit and one artifact reference are expected.

Use the [fixture](../tests/fixtures/matrixlink_v1.json) with a fixed clock
at 2030-01-01T00:00:05Z. The report expires at the task deadline. Preserve
historic observations and recheck when the version, endpoint or scope changes.
A replay cannot certify liveness, resolve grants or prove a remote side
effect. MatrixLink must authenticate callers, resolve references and
reconcile durable receipts before any retry. The OS decides whether to advance.

## Tests

Run `python -m pytest -q -rs tests/test_matrixlink_profile.py`.
For the two optional integration checks, install httpx, jsonschema and
PyYAML. Put the matrix-os root at `02880eb2e4` and the matrixlink
`libs/matrixlink/src` directory at `6210113356` on PYTHONPATH. The real
client uses an in-memory HTTP transport restricted to the fixture endpoint.
The second stream replays the accepted event and completes without another
task submission. No SDK, paid provider or external endpoint is needed.
Retire this profile by ceasing to call replay. Existing card linting stays available.
