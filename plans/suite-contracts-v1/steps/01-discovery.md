---
id: 01-discovery
status: pending
depends_on: []
touches:
  - plans/AGENTS.md
  - server.py
  - suite_advertise.py
  - suite_descriptors.py
  - test_suite_discovery.py
lane: none
requirements: [R1, R2]
gate: python3 scripts/build_indexes.py && python3 scripts/check_context.py && .venv/bin/python -m unittest -v test_suite_discovery test_jobs test_album_spaces test_fs_policy
test_level: full
claimed_by: ""
claimed_at: ""
evidence: "2027-01-01. Implementation f35e2b82f33fa50d8cfb4cb4f2ef45ccc24fc2d9. See Verification below."
---

# Extend archive discovery

## Change

Run `python3 scripts/build_indexes.py`. Implement [R1 and R2](../spec.md).
Copy `fixtures/suite_advertise.py` unchanged to `suite_advertise.py`.
Put `fixtures/descriptors.json` in `suite_descriptors.py` as a constant.
Embed fixed expectations from `fixtures/discovery.json` in the new test.

Match both schemas exactly. Keep the guarded size limit, filesystem
scope and native errors. Check raw keys and types before SDK coercion.
Pass only supplied discovery fields to `page`. Use public ID `archive`,
the live schema pairs from tools/list and the negotiated protocol.
Do not probe files or backends for v1. Reject unknown fields, booleans
as numbers, unsupported versions and a filter without a version.

## Done when

Use real stdio. Compare the old response and the filtered example.
Recompute every digest. Check all one-item pages through null. Test
a same-count swap and a schema change at the same version. Require
`stale_cursor` on restart, after 300 seconds and after a query change.
Test private value redaction and both extraction paths in R2. Keep the
existing smoke assertions and all platform diagnostics.

## Record

Record the gate, result, revision, date and skips in evidence.
Keep the gate, scope, seed fixtures and existing assertions intact.

## Verification

On 2027-01-01, `git status --short --branch` showed a clean step branch.
`git log -5 --oneline` showed seed revision `01f980b`. No earlier step
work was present. The implementation commit is
`f35e2b82f33fa50d8cfb4cb4f2ef45ccc24fc2d9`.

- `python3 scripts/plan_preflight.py plans/suite-contracts-v1` returned 0.
  It found no errors or notes.
- `python3 scripts/build_indexes.py` returned 0. It added the plan to
  `plans/AGENTS.md`. `python3 scripts/check_context.py` returned 0.
- `cmp plans/suite-contracts-v1/fixtures/suite_advertise.py suite_advertise.py`
  returned 0. In-process checks with `.venv/bin/python -c` found that
  only the old capabilities schema differed. All 17 schema digests then
  matched. The embedded roster and example matched both seed JSON files.
- `timeout 60 .venv/bin/python -m unittest -v test_suite_discovery`
  timed out in the sandbox during stdio setup (exit 124).
  `timeout 5 .venv/bin/python -c 'import anyio; print(anyio.run(anyio.to_thread.run_sync, lambda: True))'`
  also returned 124 there. It printed `True` outside the sandbox.
  The same focused test command then ran 3 tests outside the sandbox.
  It returned 0.
- `timeout 90 .venv/bin/python -m unittest -v test_suite_discovery`
  returned 0 for 5 tests after the extraction tests were added.
  `timeout 90 .venv/bin/python -m unittest -v test_suite_discovery.Discovery.test_selected_route_handoff test_suite_discovery.Discovery.test_extraction_scope`
  returned 0 for both tests.
- `python3 scripts/build_indexes.py && python3 scripts/check_context.py && .venv/bin/python -m unittest -v test_suite_discovery test_jobs test_album_spaces test_fs_policy`
  ran in order. Each command returned 0. The five context checks
  reported OK. The test command ran outside the sandbox. It ran 21 tests
  in 25.813 seconds with no failures, errors or skips.
- `git diff --check` and `git diff --cached --check` returned 0.
  `git diff --cached --stat` listed only the five declared paths.
  `git add` and `git commit` returned 0. `git rev-parse HEAD` confirmed
  the implementation revision. The worktree was clean after the commit.

The tests used real archive stdio and a synthetic GPX peer. The parent
checks live peer calls. The driver runs the full level, including smoke.
These checks remain outside this focused gate.

## Resume notes

(none)
