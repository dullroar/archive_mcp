# Agent contract

This repository provides local archive conversion, verified ZIP intake,
file verification, saved page review and a host for typed MCP tools.
Use `archive.list_archive_formats` before `archive.convert_archive`.
For large ZIPs use `archive.cache_extraction_plan` and
`archive.run_extraction_job`. For [Takeout album recovery](README.md#recover-takeout-album-names-with-a-trailing-space-or-period),
use `archive.plan_extraction`, `archive.extract` and `archive.verify_extraction`.
Only this sequence accepts the recovery flags. Keep recovery decisions in the trusted host.
Keep originals intact. Use separate roots for inputs and derivatives. Preserve the
extraction plan, no-replace publication, readback, receipts and restart checks.
Use synthetic fixtures. Keep personal media and review data outside the checkout.

## Standing rules

1. Keep PII, secrets, keys, tokens, passwords, personal paths and private host names out of all tracked files. This includes memory, plans, docs, logs and examples. Use placeholders. Git history retains deleted text. Keep working files outside the repository (see [the plan index](plans/AGENTS.md)).
2. Start all work on a branch, including in a linked worktree. Create the branch first or use `git worktree add -b <branch> <path>`. Change `main` only through a PR whose checks pass.
3. Use Simplified Technical English (ASD-STE100) or close to it for all Markdown and other English text. Use short sentences, one idea per sentence, active voice, simple words and consistent terms.
4. Get user authorization before you push, publish or force-push. "PR it" or `/prit` authorizes you to push the current branch, open a PR, merge it and delete the merged branch. This excludes other branches and force-push. See [the PR guide](docs/prit.md).
5. Keep the controls intact. You may run local checks at any time. CI always runs them. Do not change or disable the controls, the pin (`scripts/controls-requirements.txt`), `controls.toml` or the workflows to make an unrelated task pass. The driver fails a step if you change its gate or a file outside `touches`. See [routing](docs/routing.md).
6. User instructions come first. If sources conflict, use this order: user, this file, the named plan, `docs/`, `memory/`, code and tests, old notes.

<!-- BEGIN SHARED IMPLEMENTATION RULE -->
## Implementation rule

Before planning or changing code, confirm the need and trace the callers and data. Choose a solution in this order: existing repository code, standard library or platform features, installed dependencies, then a small complete implementation. Justify each new dependency, abstraction or option with a current requirement. Remove obsolete code when the contract permits it. Preserve security, accessibility, validation, error handling, correctness and effective tests.
<!-- END SHARED IMPLEMENTATION RULE -->

## Context

`memory/`, `plans/` and `scripts/` each have a generated `AGENTS.md` index. Its header holds the rules of that folder. `docs/` is for humans and has an index that you edit by hand: `docs/README.md`.

1. Read `memory/AGENTS.md`, `plans/AGENTS.md` and `scripts/AGENTS.md`.
2. Open only the files whose "Read me when" or "Run me when" line matches your task.
3. Stop when you know the decision, the files, the limits and how to verify.

A memory file starts with this front matter. The index is built from it.

```yaml
---
gist: "Read me when: <the situation in which an agent needs this file>"
---
```

### Plan rules

- A step file has front matter: `id`, `status`, `depends_on`, `touches`, `lane`, `gate`. A step is done only when its `evidence` is recorded.
- Give each step its own worktree and branch where steps can run in parallel.
- Run `python3 scripts/plan_preflight.py plans/<plan>` before the first run and after any change to `depends_on`, `touches`, `lane` or `gate`. CI runs it on every plan. The live control `plans.graph` sees only the steps that are ready now. It does not see conflicts that can occur later.
- Fix a preflight error with `depends_on`. Put one step of the pair after the other. Do not remove a path from `touches` to pass preflight. The driver fails a step that writes outside `touches`.
- **Hook rule.** A later step can add a registry entry, plug-in, gate or configuration key that earlier code already calls when it exists. List the earlier test files in the later step's `touches`. State which setup changes are allowed. Prefer earlier tests that already satisfy the hook.
- Apply the hook rule when earlier tests count or list items that a later step adds. Include the earlier test files in `touches`, or write those tests to check a minimum or a named item instead of an exact total or list.
- **Contract rule.** If a step writes a file that earlier code reads or validates, check that the existing code accepts the required folder, name and format before the run. If it does not, add a small step to change that code first. Do not bypass the reader in a test. The real command would still fail.
- **Gate rule.** A step has a focused gate: the tests that prove its change. Do not put the full suite in each gate.
- **Level rule.** `test-levels.toml` holds the test levels and the sensitive paths of this repository. A step that changes a sensitive path owes a broader level before the merge. Set `test_level` in the step file when the paths do not show the risk. The `full` level equals the gate in "Local and hosted verification".
- **Schedule rule.** The driver runs the broader levels: a regression check after a batch of merged steps (if declared), and the `full` level on the plan head when all steps are done. Hosted CI on the pull request head stays the release gate. See the [planner guide of the runner](https://github.com/dullroar/ralph-looper/blob/main/docs/planning.md#the-test-schedule).
- If the cause is outside the step, the worker records it in "Resume notes", sets `status: blocked` and does not retry. The orchestrator or operator takes over. See [how to reopen the step](docs/ralph-looper.md#when-a-step-blocks-for-a-cause-outside-the-step).

### Generated indexes

Run `python3 scripts/build_indexes.py` after any change to a memory, a plan or a script. CI checks index freshness and fails if an index is stale.

## Validation

Run the smallest check that proves your change. For any change to Markdown, memory, plans or scripts, run `python3 scripts/check_context.py`.

### Test setup and ownership

- Load and validate shared immutable inputs once per run or isolated worker. Give each test its own mutable files, state and environment.
- Check the existing assertion owner before you add a test. Preserve each distinct input, failure and execution boundary.
- Before you retire an assertion, map it to a retained owner. Update the links from every requirement and gate that it covers.

### Local and hosted verification

Run the complete local test and context gate from the repository root.

```sh
set -e
python3 scripts/secret_guard.py --tracked
controls_bin=$(python3 -c 'from scripts.check_context import pinned, ensure_environment; print(ensure_environment(*pinned()).parent)')
PATH="$controls_bin:$PATH" python3 -m deterministic_controls check --root . --profile ci --format json
python3 scripts/plan_preflight.py --all
PATH="$controls_bin:$PATH" python3 -c 'import deterministic_controls'
PATH="$controls_bin:$PATH" python3 -m unittest discover -v -s tests
python3 scripts/check_context.py
.venv/bin/python -m unittest -v
.venv/bin/python smoke.py
```

To mirror the PR-only range guard, run `python3 scripts/secret_guard.py --range "$BASE_SHA..$HEAD_SHA"` with the actual base and head commits. Record `git rev-parse HEAD` and the working tree status with the results. Verify the hosted workflow and required job conclusions on the exact PR head before merge. Treat missing, stale, skipped, neutral and failed evidence as distinct from success. Report test skips and their reasons. A required test or prerequisite that skips does not prove that it passed.

Supply the PR number and workflow run ID for these hosted checks.

```sh
gh pr view "$PR_NUMBER" --json headRefOid,url
gh pr checks "$PR_NUMBER"
gh run view "$RUN_ID" --json headSha,status,conclusion,jobs,url
gh run view "$RUN_ID" --log
```

Compare the PR head with the run head and the checkout SHA in the log. Check the required job names and conclusions. Recheck after the head changes.
