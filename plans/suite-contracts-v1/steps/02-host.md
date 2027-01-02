---
id: 02-host
status: pending
depends_on: [01-discovery]
touches:
  - tool_policy.py
  - host.py
  - test_tool_policy.py
  - test_suite_host.py
lane: none
requirements: [R2, R3, R4, R5]
gate: .venv/bin/python -m unittest -v test_suite_host test_tool_policy test_host test_handoff test_suite_discovery
test_level: full
claimed_by: ""
claimed_at: ""
evidence: "2027-01-01 MST (2027-01-02 UTC) at 269ce24a91280c38ed3488f6fb2d6c0551225624. Gate exit 0. 32 tests. No skips. See Verification."
---

# Enforce the reviewed routes

## Change

Implement [R2 through R5](../spec.md). Extend only the explicit entries
in `tool_policy.py`. Leave aliases, private limits, overrides and retry
rules intact. In `test_tool_policy.py` update only the expected counts
for ffmpeg (21), gpx (16), metadata (35), pandoc (4) and vips (33).
Keep archive (17) and mbox (8). Embed the fixed public policy map from
`fixtures/policies.json` in the new tests. Compare every qualified key
and value. Check actual default deadlines at `asyncio.wait_for`.

In `Host.call`, separate the selector from the native `tool` field.
For example, accept a second positional selector and take the old
keyword selector from arguments only when the positional one is absent.
Keep all validation on one path. Test both legacy forms and the filtered
call through the host. Assert the exact arguments received by the session.

For `pandoc_convert`, test the mixed batch in `fixtures/routes.json`
as one text block and as a structured `result`. Preserve the exception
type, code and public representation. Make the original text or object
available on that rejection only, for example as `exc.private_result`.
Omit it if JSON encoding fails or exceeds 16 MiB. Never truncate it.
Do not keep shared failure state. Check a subsequent call, a malformed
return, an oversized return and a transport failure. Test that the batch
runs once and produces no output receipt or public payload.

## Done when

Use the new tests for the routes, extraction grants and all cases in
[R5](../spec.md#r5-consumer-routes). Embed the required synthetic examples
in the tests. Follow [the WebP handoff](../handoff.md) exactly.
Test both old and new peers. Compare advertised, enabled, registered
and client-bound names. An unknown client view stays unknown.
Test a missing peer, same-count swap, changed output schema, wrong
protocol and unclassified write. Keep unrelated routes available.
Keep the originals, ledger and private state separate. No sibling
checkout or active server is required.

## Record

Record the gate, result, revision, date and skips in evidence.
Keep the gate, scope, seed fixtures and existing assertions intact.

## Verification

The implementation commit is `269ce24a91280c38ed3488f6fb2d6c0551225624`.
The local date was 2027-01-01. `date -u` reported 2027-01-02.

- `git status --short --branch`, `git status --short`, `git log -5 --oneline`
  and `git rev-parse HEAD` showed a clean start at
  `2e29a185800509f29f3599485ae48af82c3f3f79`. No earlier step work was present.
- `cat`, `head`, `tail`, `sed`, `rg`, `ls` and `wc` read the rules, plan,
  fixtures, callers, controls and tests. These commands returned 0.
  `python3 scripts/plan_preflight.py plans/suite-contracts-v1` returned 0.
  It found no errors or notes.
- Before the change, `.venv/bin/python -c` with `inspect.signature(Host.call).bind`
  returned 1 for filtered discovery. It reported
  `TypeError: multiple values for argument 'tool'`. A registry comparison
  with `.venv/bin/python -c` returned 0. It found 126 entries and the eight
  missing keys. A schema comparison returned 0. Reduced consumer schemas
  did not reproduce the four native digests.
- `timeout 5 .venv/bin/python -c 'import anyio; print(anyio.run(anyio.to_thread.run_sync, lambda: True))'`
  returned 124 in the sandbox. It returned 0 and printed `True` outside it.
- `.venv/bin/python -m unittest -v test_suite_host` returned 0 for 6 tests
  and later for 13 tests. `.venv/bin/python -m unittest -v test_suite_host.Routes`
  returned 0 for 3 tests on both runs.
  `.venv/bin/python -m unittest -v test_suite_host.WebP` returned 0 for 1 test
  and then for 4 tests on both later runs. No tests skipped.
- Two `.venv/bin/python -c` comparisons returned 0. The embedded policy map,
  routes, private WebP schema and examples matched all four JSON files.
- `.venv/bin/python -m unittest -v test_suite_host test_tool_policy test_host test_handoff test_suite_discovery`
  ran once outside the sandbox. It returned 0 for 32 tests in 41.998 seconds.
  There were no failures, errors or skips.
- `git diff`, `git diff --stat`, `git diff --numstat` and `git diff --check`
  returned 0. `git add -- host.py tool_policy.py test_tool_policy.py test_suite_host.py`
  returned 128 in the sandbox. The linked Git index was read-only.
  The same command outside the sandbox returned 0.
  `git diff --cached --check` and `git diff --cached --stat` returned 0.
  Only the four declared paths were staged.
  `git commit -m "Enforce reviewed peer policies and verify private host handoffs"`
  returned 0. `git rev-parse HEAD` confirmed the revision above.
  `git status --short --branch` showed a clean tree.
- `python3 scripts/build_indexes.py` returned 0 with no index changes.
  `python3 scripts/check_context.py` returned 0 for all five checks.
  `git diff --check` returned 0. Only this step file changed for evidence.

The four consumer examples supply native digest pins without the full
consumer schemas. The tests check each advertised pin and reject a changed
pin. They also check the session digest over both synthetic schemas and
the protocol. The parent checks the native schemas and calls on the child
heads. The driver runs the full level. Neither check is part of this gate.

## Resume notes

(none)
