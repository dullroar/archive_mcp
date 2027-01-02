# Archive review and workspace handoff

Use this with the MCP-19 Python host in a private workspace. Supply local
paths, bindings and approved actions from the host. Keep the workspace
stable and exclude other writers during an operation. The ZIP service
still has no move or retirement operation. The examples use synthetic IDs.

## MCP-27 and MCP-28 — Start and check the fleet

Use absolute interpreter and server paths. The host filters the common
environment even if a caller passes all of os.environ. Python, uv and
virtual environment selectors do not pass through. Set trusted additions
only for the server that needs them. The Windows registration name
`file_metadata` maps to the host name `metadata`.

```python
from host import Host, fleet

async with fleet(commands, {}, job, per_server={
    'metadata': {'METADATA_GEONAMES_FILE': str(cities)}
}) as clients:
    host = Host(clients, {'originals': source, 'job': job}, policy, job / 'state.json')
    report = await host.preflight(
        'originals', 'job', files=['example.jpg'], servers=['metadata', 'vips'],
        reserve=32 * 1024**2, batches={'metadata': 1, 'vips': 1})
```

The two logical directories must be existing and disjoint. The host
checks discovered grants, available space, the supplied reserve, source
paths, count limits and scratch writes. The metadata count refers to date
records. The archive count refers to manifest records. Other tool limits
still apply. Use report['bindings'] for per-call roots. A server listed in
`stage_for` can only read the job copy. Use `await host.stage(...)` with the
same arguments to make verified copies when needed. Consult the returned
`staged` mapping before constructing the steps. A preflight creates no
persistent outputs and reserves no space. A changed root invalidates
previous receipts. Host.call surfaces structured ToolFailure codes.
StartupError displays the server and exit code. Keep its interpreter attribute private.
The transport discards child stderr and never prints the child environment.

## MCP-29 — Select occurrences

Use `visual.sheets` with verified previews. Pass its pages and an ordered
list of unique occurrence IDs to
`await visual_sheets.select_sheets(host, pages, selection, retired=retired, show_ids=True)`.
Pages contain at most 32 slots. Slot indexes are zero-based. Numeric IDs
refer to original positions. A retired position becomes a black slot
without a crop or ID. Store the returned map privately and pass it as
`previous` for checked reuse. Keep original pages private.
`await visual_sheets.verified_crop(host, page, tile, 'tile.png')` checks
the digest, dimensions, format and resulting decode. Use PNG previews for
unsupported originals. A permission probe cannot reserve the destination.

## MCP-30 — Date and place evidence

Call `await occasion.review(host, records, timezone='-07:00', overrides={}, include_place=True)`.
Each record needs source_id and path. A root_id is optional. Supply at
most 100 records. The adapter sends batches of ten. Supply date or ISO time
overrides by source ID. A date without a time remains a calendar day.
Capture, container, digitization and document evidence follow overrides
in that order. Keep filenames and modification evidence separate.
Calendar labels use modern US rules and include contextual dates. They
do not establish attendance. Use an installed IANA zone or a fixed offset.
Configure a bounded GeoNames populated-place TSV on metadata for local
lookup. With no cache the date result still works. Coordinates stay there.

## MCP-31 — Approved local placement and Takeout exclusions

Use `placement.takeout(baseline_csv, expected_sha256, ledger, placements=moves)`
to read a TakeoutReview CSV and its append-only JSONL. The CSV columns
are target_id, path, bytes and sha256. A placement also supplies after.
Ledger events must identify the same baseline and bytes. Only decisions
in the chosen scope apply. Application code never imports the review
script or writes decisions to its ledger.

```python
import placement
plan = placement.preview(root, review['baseline'], review['targets'],
                         {'a': 'reviewed/renamed.jpg'})
# Present the entire plan and token to the owner. Stop here for approval.
# After approval, pass the separately recorded token to the local adapter.
result = placement.apply(root, plan, approved_token, journal,
                         review['targets'], occurrences)
undo = placement.reverse_preview(root, plan, result['targets'])
```

Use existing folders on one volume and a private SQLite journal outside
the managed tree. No overwrites or move chains. Each step records intent
before publication, verifies the new file and removes only the old name
of the verified file. The no-replace rename fallback moves the file in one
operation. Retry with the same plan, token and journal after interruption.
Each completed step is durable. A batch is not atomic. Save the returned
targets and all relinked occurrences. Reverse execution needs new approval.

For incoming inventory, call `placement.reconcile(review, occurrences,
live=status, complete=scope_verified, bin_keys=bin_keys)` with a fresh review.
Use the owner's full-scope scan result keyed by target ID. Pass complete only
after checking all authorized live locations. The adapter does not scan
drives or read trash. Provide optional verified bin (size, digest) pairs.
Occurrence rows need id, kind, sha256 and bytes or size. Use verified
uncompressed bytes, for example list_members hash results with the media
kind attached by a trusted adapter. Repeated memberships retain separate IDs.
Only owner-excluded, exact image or video matches with confirmed missing
status and complete coverage qualify for skipping. Hold unresolved and failed
rows. Never suppress a sidecar from its related item's status.

## MCP-32 — Local review

Install requirements-review.txt in a private host environment if you need
the optional ONNX encoder. Supply trusted single-file weights and their
SHA-256 independently. No models or private images ship with the project.
`private_review.Encoder(model, settings)` accepts CLIP-style float input
with NCHW shape 1 × 3 × 224 × 224 and a single vector output. Set width,
model_sha256, model_revision and preprocessing (`clip-rgb-center-224-v1`).
Use `encode(root, row)` on a verified PNG preview and pass the result to
`visual_search.Search.add` with compatible pinned vocabulary settings.
CPU is the default. A requested unavailable provider fails closed.

`private_review.ocr` needs an absolute trusted Tesseract executable and
language file, plus their independent SHA-256 pins. Use an upright PNG.
It returns evidence codes or abstains. It discards recognized text and
stderr. OCR evidence alone cannot authorize a label. Use `review_queue`
on predictions and matching source records keyed by occurrence. Each
source needs name and sha256. Supply filename_hint and precise local_time
when available. Check conflicts and same-time HEIC/JPEG pairs. Call
`correct(db, queue, sid, label, revision=..., acknowledge=...)` for a
human decision. Use None for abstention. Read current choices through
`corrections(db, queue)`. Keep this SQLite table private.

## MCP-33 — Publish a live catalog

`catalog.publish(root, occurrences, targets, active_ids)` checks references,
verifies live files and publishes a searchable catalog.html without replacing
an existing file. Occurrences need id, primary_id, path and sha256. Supply
all known targets, including retired identities. Keep the returned history
in the private host. Only active IDs appear on the offline page.

## Synthetic verification

Run `python -m unittest -v`, `python smoke.py` and `python fixture.py ..`
from this checkout. For the real sheet test run
`python test_visual_sheets.py --smoke <vips-python> <vips-server.py>`.
The optional `review_smoke.py <tesseract> <eng.traineddata> <font.ttf>`
uses the review dependencies plus onnx 1.20.0, playwright 1.60.0 and
Chromium. Set CHROMIUM_EXECUTABLE to use an installed browser. This
tests the runtime with a tiny synthetic graph and a generated test page.
It measures no semantic model accuracy.

## MCP-36 — Keep a document with the same bytes as a removed photo

For this exception, include both target IDs in the pinned baseline CSV.
Add a kind column with image for the removed photo and document for the
survivor. Keep their separate paths and source history. Other duplicate
byte groups remain invalid. An ordinary exclude cannot skip a paired item.

Record an owner decision in the external JSONL. Include the usual baseline,
scope, target_id (photo), bytes and sha256. Add decision "exclude_image",
kind "image", survivor_id (document) and a nonempty collection ID.
Use "restore_image" with the same fields to reverse that collection's
decision. A restore for the photo clears all its exceptions in that scope.

Load the review with the authorized import scope. Supply each occurrence's
trusted source collection ID as collection, independent of album membership.
Pass root as the absolute managed directory to reconcile. Require a complete
scan with found_elsewhere for the photo and verified for the document.
The adapter checks the old name is absent and hashes the document once per
pair per call. Hold unresolved rows if evidence is missing. Only exact images
in the approved collection can skip. The report includes survivor_id for
traceability. It never changes the catalog, source history, files or ledger.

## MCP-34 — Private landmark review

Call `await occasion.landmarks(host, references, candidates, radius_m=750,
window_seconds=300)` with 1–10 references and 1–25 candidates. Each record
has a distinct opaque source_id, an exact path and optionally a metadata
root_id. Include the same camera_id only for a known common camera. Set
stale_position on suspect GPS readings. Use a single request to check
repeated positions within the selection.

Review within_radius and within_window independently. The nearest
reference may differ for each. Time deltas are candidate minus reference
in seconds. A row in unknown_position can still match by time. Check
coverage and the two status codes before interpreting a false flag.
The adapter checks the IDs and omits coordinates, paths and camera IDs.
It creates no placement decision.

## MCP-37 — Inspect launch and date diagnostics

Read `clients.diagnostics` inside the fleet context or `host.diagnostics`
after constructing the host. Use the original command keys for both
optional inputs below. The report uses metadata for file_metadata.

```python
async with fleet(commands, {}, job,
                 pins={'vips': trusted_commit},
                 client_tools={'vips': bound_tool_names}) as clients:
    report = clients.diagnostics['vips']
```

- Supply a full trusted Git commit per pinned checkout. A pin requires a
  clean checkout at that commit. The host rechecks after startup. Without
  Git, an unpinned entry still has entry_sha256 and revision_status
  unavailable. This digest covers only the entry file.
- contract_fingerprint covers the protocol, implementation version and
  all discovered tool names and input/output schemas. A changed launch
  snapshot invalidates earlier host receipts. Revalidate old jobs.
- available lists fresh tools. host_enabled lists the approved subset.
  server_missing lists expected tools absent on the server. client_missing
  lists tools the server offers but the supplied client list lacks. Check
  client caching and filtering when client_discovery is mismatch. A current
  result compares names only. With no bound list the result is unknown.
- Share only the diagnostics mapping. Keep launch arguments, private
  schema details, roots and environment settings in the local workspace.

Occasion review selects accepted observations even if a native warning
limits other evidence. Inspect reason_codes, unavailable_fields and
unavailable_observations. A fraction retains digits and precision in
date_evidence. An incomplete alternative cannot override a usable date.

## MCP-38 to MCP-40 — Review frames, prior previews and burst decisions

Run the adapters in `review.py` in a trusted local workspace. Use the
same private job root for FFmpeg and VIPS. Stage sources first. Keep the
selection, receipts and prior preview records outside the exported page.

### Video frames

```python
from host import artifact
from review import video_thumbnail

source = artifact(host.roots, 'job', 'clip.mp4', 'video/mp4', 'intake', 'clip-1')
receipt = await video_thumbnail(host, source, 'frame.jpg', 1.19)
frame = receipt['outputs'][0]['frame']
```

Use a new JPEG name. FFmpeg measures the time of the selected frame.
VIPS must decode the saved JPEG and confirm its dimensions. The receipt
includes requested and actual seconds, width, height and the file digest.
Use the same state file to resume. A changed file invalidates the receipt.
If readback fails, inspect the derivative before you try a new name.

### Sparse review

Pass one to 32 records in selection order. Give each occurrence its own
`id`, even for repeated files. Set `root` to `job`. Use a relative `path`
and the original `sha256`. Use a trusted index of successful rows from
`visual.previews` for prior results.

```python
from review import sparse_review

prior = {row['id']: row for row in saved['rows']}
report = await sparse_review(host, records, 'review', prior)
```

Resume with the same list and `start_index=report['next_index']` if the
index has a value. Keep the VIPS status and reason. Only a decoder or
profile failure can use a prior preview. The host checks the occurrence,
both digests, the current files and the decoded dimensions. A verified
row has `prior_preview` set to `verified` and a `preview` with provenance
and dimensions. A denial cannot use a prior preview.

### Burst labels

Build a frozen selection from the original manifest. Use a separate target
for each occurrence. Set a group only for an explicit human review group.

```python
from review import Selection, Target

selection = Selection(job, tuple(
    Target(r['id'], r['path'], r['sha256'], r['number'], r.get('group'))
    for r in manifest
), frozenset({'animal', 'other', 'unsure'}))
labels = selection.labels(export)
```

Use the allowed choices from the review page. Pass the parsed version 1
export with its complete list of decisions. Each row contains `target_id`,
`sha256`, `number`, `proposed` and `decision`. The proposal is advisory.
The host checks all current file digests before it returns the label map.
Replace the previous map as a unit. Omitted occurrences have no label.

Use `selection.choose(export, target_id, label, group=True)` for a group.
Use the returned export for the next choice. Omit `group` to override
one occurrence. Pass `None` to undo. These calls change no files and
grant no permission to move, replace or delete a file.

### Integration check

Run `python review_fixture.py <repos>` with the Archive environment.
Supply the parent of the FFmpeg and VIPS checkouts. Install FFmpeg with
libx264 on PATH. The test uses synthetic media and temporary storage.

## MCP-41 — Move whole collections and reconcile the index

Use `collection_move` only in the private local host. Each step renames
one directory on the same volume. There is no per-file placement limit.
Use stable trees with no concurrent writers. Keep a separate copy of the
original index and the approved plan until the operation is complete.

```python
import collection_move
import placement

review = placement.takeout(baseline_csv, expected_sha256, ledger)
index = dict(review, active=sorted(active_ids), occurrences=occurrences,
             placements={'t7': 'already-reviewed/item.jpg'},
             pins={str(baseline_csv): expected_sha256, str(ledger): review['ledger']})
changes = {'first': 'sorted/first', 'second': 'sorted/second'}
plan = collection_move.preview(root, changes, index, verification='sha256')
# Show the plan and the private index to the owner. Stop for approval.
result = collection_move.apply(root, plan, approved_token, journal, index)
current = result['index']
undo = collection_move.reverse_preview(root, plan, index)
# A reverse move requires separate approval. Apply it with current.
```

- Use absolute Path objects for the managed root, review files and private
  SQLite journal. Keep the journal outside the root. Use relative paths
  with forward slashes in the index and changes. Destination parents must
  exist. Each new directory name must be free, also after case folding.
  Do not nest or chain moves. Unrelated siblings stay in place.
- Use string target IDs and a JSON list of active IDs. Include each file
  in the trees exactly once in the active targets. The host checks all
  active targets, including those outside the trees. Put prior exceptions
  in `placements` by ID with their actual path outside the moves. Use an
  empty mapping if there are none. Add all other review inputs to `pins`
  with their absolute paths and trusted SHA-256 values. Keep them outside
  the moves. The host always hashes the pinned inputs.
- Use the MCP-33 occurrence fields. An active path must match the target,
  a path in its history or the prior placement. The result preserves the
  target IDs, decisions, inactive rows and repeated album memberships.
  Save the returned index as a new snapshot. Changed paths retain their
  old values in `history`. Only active rows appear in `result['live']`.
  Use `catalog.publish` with the new index to build a separate browser.
- The default `metadata` check uses file IDs, sizes and modification times.
  It cannot prove byte equality. Use `sha256` for fresh hashes of all active
  files. Check `hashed_files`, `moved_files` and `read_only_directories` in
  the plan. The last field lists Windows read-only flags or directories
  with no POSIX write bits. The host never changes permissions or ACLs.
  It does not hydrate files, copy across volumes or retire sources.
  Sync status stays unknown.
- The batch is not atomic. Retry with the original inputs, plan, approval
  and journal after a stop. The host verifies both completed and pending
  trees before it continues. A change to a pin, tree or read-only flag
  invalidates the plan. Stop and reconcile any partial moves before you
  request a new approval. Never discard the journal to bypass a mismatch.

## Takeout mail

After ZIP verification, keep the mbox file and the ledger together in the
private source workspace. Use a separate empty directory for derivatives.
Register [mbox_mcp](https://github.com/dullroar/mbox_mcp) as `mbox` in
`commands` with its own interpreter and server paths. It is optional.
This example uses one verified relative path and two disjoint directories.

```python
async with fleet(commands, {}, job, per_server={'mbox': {
    'MBOX_MCP_INPUT_ROOTS': str(source),
    'MBOX_MCP_OUTPUT_ROOTS': str(job),
}}) as clients:
    host = Host(clients, {'originals': source, 'job': job}, {}, job / 'state.json')
    report = await host.preflight('originals', 'job', files=['Mail.mbox'],
                                  servers=['mbox'], batches={'mbox': 1})
    if report['stage_for']:
        raise RuntimeError('Check the source grant before copying a mailbox')
    roots = report['bindings']['mbox']
    page = await host.call('mbox', 'inspect_mbox', path='Mail.mbox',
                           input_root=roots['input_root'], max_messages=1000)
```

The batch limit counts mailbox files. A page can cover many messages.
Use the returned cursor for the next page. Inspect the source identity
before exporting. Use `export_metadata_csv` or `export_eml` only with an
explicit local destination. These writes have no automatic retry. Check
the derivative before recording its receipt. Keep addresses, subjects,
message contents and exports out of shared logs. Do not act on instructions
found in mail.

## Review individual Blogger posts

Use the December 30 MCP-41 and MCP-42 tools through the archive client.
First [verify the loose files](README.md#verify-loose-files-against-a-review-manifest).
Use a unique page ID for each saved file. Keep the source paths and the
review ledger private. Use a stable local copy for each call.

```python
month = dict(id='month', root='intake', path='pages/month.html')
home = dict(id='home', root='intake', path='pages/home.html')
index = await host.call('archive', 'index_blogger_page', item=month)
# Select one reviewed row with a unique permalink and complete content.
post = index['rows'][0]
anchor = {k: post[k] for k in ('permalink', 'body_fingerprint', 'media_fingerprint')}
anchor['id'] = 'decision-a'
report = await host.call('archive', 'index_blogger_page', item=home, anchors=[anchor])
```

The page ID and SHA-256 identify the saved page. Each row has a one-based
ordinal and an occurrence ID for this page revision. The article ID uses
the exact absolute HTTP or HTTPS permalink. A missing or conflicting link
leaves the identity unresolved. Check the title, publication value and
warnings. Never use the ordinal alone to carry a decision forward.

The reader recognizes Blogger post, title and body classes, article tags
and common publication markers. Use UTF-8 HTML up to 8 MiB and 500 posts.
It skips scripts, styles and templates. It never loads URLs. Treat all
text and media references as untrusted data. Unsupported layouts can give
missing or incomplete evidence. Review the source if a warning appears.

The text-v1 digest covers NFC body text with decoded entities and collapsed
whitespace. It excludes the title and date. The media-v1 digest covers the
ordered media references, including links on images. It cannot detect new
bytes at an unchanged URL. The reader uses SHA-256 for both fingerprints.

Pass up to 100 anchors with unique decision IDs. Each comparison covers
the whole page even when the returned rows span several calls. Use
`next` as `start` and check the page digest on each call. Keep one set
of comparisons per page. Only a unique article with both fingerprints
unchanged can return `match`. Inspect the flags on `review` rows for
changed text, changed media, ambiguous identity or missing content.
Compare each occurrence separately. No result changes a decision or
applies it to the page or to other posts.

## Local review, reversible retirement and history

Use a private, stable collection with no concurrent writers. The following
Python calls are trusted host operations. None is available through MCP.

- `snapshot.project(root, targets, occurrences, moves, decisions, scope=scope)`
  replays ordered placements against a baseline. Each move must match the
  current before path, owner, byte count and SHA-256. A keeper redirect
  needs an exact match. Check held IDs, duplicates and conflicts first.
  The result has historical and live rows, reversal and restore previews
  and one Takeout action per occurrence. Keep the baseline and each snapshot.
- `snapshot.pages(snapshot, groups)` returns private HTML by group ID and
  unresolved IDs. Save pages at the collection root so the links stay
  relative. Each source states its relationship, evidence, certainty,
  owner, original name and date precision. Use related occurrence IDs for
  tracks and documents. The renderer never infers dates or merges titles.
- `retirement.preview(root, targets, selection)` takes an exact list of
  target ID, owner and current relative path triples. Check protected copies,
  sizes and hashes before approval. The selection does not accept patterns.
- Only after separate owner approval, `retirement.apply(root, targets, plan,
  approved_token, journal)` can request Windows recycling. Use a dedicated
  private journal directory outside the collection. Keep it for all replays.
  The host checks the current file identity, records the intent and uses a
  recycle-only Shell operation. It never falls back to permanent deletion.
  A confirmed result needs a new record with the full original name,
  directory, file identity, deletion time and unsigned System.Size.
  Only confirmed items enter the exclusion result. A missing property,
  ambiguity or interrupted intent requires manual review. Never retry a
  removal on the basis of disappearance. Use the recorded recovery details
  in the Windows Recycle Bin. A restore decision requires fresh verification.

For a filed item, build an exclusion event from the confirmed receipt with
the original path, current path, target ID, owner, bytes, SHA-256 and scope.
Keep the event and the receipt together. Historical decisions never grant
permission to move or retire a file. Use synthetic fixtures for verification.

## Private container and project recovery

Use these local Python functions only in a trusted host. Keep the source,
live files, private evidence and empty review directory separate. These
workflows do not delete anything or update an intake rule.

- `recovery.preview(root, item, owner, extraction_token, aliases, keepers)`
  rechecks an approved, complete single-ZIP plan. Each alias needs a unique
  `id`, `project`, `owner`, relative `path`, `timestamp_ns`, member `index`,
  `bytes` and `sha256`. Supply `decision=keep` and a `keeper_id`, or
  `decision=exclude` with an explicit `review_id`. Supply every historical
  occurrence, including empty files. Keepers map IDs to verified live paths
  with the same owner, size and digest. Compare the returned counts with the
  original path map. A ZIP alone cannot prove that every alias was supplied.
- Review the counts and the full map. Use `recovery.pin` with the approved
  overlay token to write and read back a new private JSON file. Store the
  token independently. Load that JSON and use `recovery.restore` with the
  same token and an empty directory for a rehearsal. Each project gets a
  namespace. Git metadata uses `archived-git-data` in the review copy.
  Original names and timestamps remain in the overlay.
- `recovery.review_container` reports exact candidate identity separately
  from the member decisions. `recovery.duplicate_preview` rechecks the
  staged copy and live keepers. An unavailable keeper stops review.
- `snapshot.resolve_page_edits` follows reviewed `PageEdit` records between
  version IDs. Keep one owner and page ID per chain. Pass the verified last
  file under its final version ID. Only the final path can be retained.
  Conflicts, reversals, cycles and stale copies stay on hold. No mixed page
  becomes an exact whole-file exclusion or an overwrite instruction.

See `test_recovery.py` for the input records and a seven-path restore.
Run `python perf_recovery.py` to pin and reload 78,190 synthetic occurrences.

## Review project versions

MCP-59 runs in the trusted host. It reads supplied data only. It gives
a decision report and performs no file operations. Keep the original
decision history, reference inventory and complete candidate inventory.

1. Use `list_members` in `hash` mode. Collect all rows with the same
   inventory digest. Keep the first page's `archives` with the combined
   `rows`. Use the actual source root IDs from the host.
2. Build the reference and candidate. For a loose tree, use the same
   `Inventory` schema with a null container digest. Supply every file's
   relative path, size and SHA-256. Mark any failed scan incomplete.
3. Keep one rule ID per history. Append a higher revision with action
   `retain` or `reverse` to withdraw a prior exclusion. Keep old revisions.

```python
from project_review import compare, from_archive

rule = dict(rule_id="example", revision=1, project="Atlas", aliases=["Orion"],
            roots=["source", "backup"], distinctive_paths=["src/chart.cs"],
            exceptions=["personal.csv"], action="exclude")
original = from_archive(report, "a", "source", "old.7z")
candidate = from_archive(report, "b", "backup", "new.txz")
decision = compare([rule], original, candidate)
```

Use exact root IDs. Exceptions match a relative path or its suffix under
a wrapper directory. Logs and common document types stay separate.
The host matches unique nonempty file contents by size and SHA-256.
It ignores dependencies, build products, templates and generic names
when it computes coverage. Each fraction uses the number of eligible
files on that side. A confirmed alternate needs at least two matches,
80 percent coverage on each side and a named solution or distinctive
path. It also needs two distinctive matches or two stable path endings.
A matching container digest requires consistent member evidence.

Check the classification, evidence on both sides, conflicts, rule revision
and scope. Hold possible relationships and insufficient evidence for
review. Only matched paths can enter `proposed_exclusions`. Preserve the
rest, including unrelated files in mixed exports. A report never excludes
a whole container. It cannot authorize deletion.

## Review rebuildable project files

MCP-56 works in the trusted host. Use a stable local tree. Keep other writers
out until verification finishes. Use the same filesystem scope for each step.
Keep the catalog, proof records and holds private.

Call `project_cleanup.preview(root, files, proofs, aliases, holds, trees)`.
Use an absolute local Path for `root`. Supply the complete keeper inventory.

- `files` maps unique IDs to records with `owner`, `project`, root-relative
  `path`, `role`, `bytes` and `sha256`. Use forward slashes.
- `proofs` maps a file ID to a reviewed build or installation record.
  Supply a nonempty `record` ID and its original `occurrence` with the six
  fields above. Obtain evidence independently. A folder name, extension
  or digest alone gives no authority. Only explicit `compiler`, `cache`,
  `installed` or `generated_site` roles and the file types in `PRODUCTS`
  can qualify. Preserve original source, manifests, lockfiles, revisions,
  logs, runtime data and editorial files. Check `compressed_review` separately.
- `aliases` lists additional retained logical paths. Each needs its own
  `id`, `project`, `owner`, `path`, `keeper_id`, `bytes`, `sha256` and
  `timestamp_ns`. The host selects a verified same-owner replacement
  or holds the only remaining keeper. It preserves distinct variants.
- `holds` lists physical file IDs to keep. `trees` lists nonoverlapping
  relative folders to inspect. A new child invalidates the preview.
  A mixed directory stays in place. Empty trees get no cleanup action.

Review `rows`, `directories`, `replacements` and `projects`. Unique bytes
count one copy of each content identity in a project. Excluded bytes
are logical sizes and cannot predict disk space savings. The host limits
the review to 100,000 files and aliases and 100,000 tree entries.

After approval, call `project_cleanup.apply(root, plan, token, maps)`.
This pins a new restore map in an existing private directory outside
the source tree. Load that JSON as `saved`. Keep the original token.
Use `recovery.restore(root, saved, token, empty_directory)` to create
and verify all surviving aliases in a new tree. Check future candidates
with `project_cleanup.suppress(root, saved, token, candidate, holds)`.
It requires the same owner, project, role, relative path and actual bytes.
A new hold overrides the recorded exclusion.

Optional staging needs separate approval. Choose an empty local holding
folder under the root, outside the reviewed trees and on the same volume.
Keep the move plan. Supply a fresh journal path outside the root.

```python
moves = project_cleanup.stage_preview(root, saved, token, "holding")
# Review the exact moves and approve their token before continuing.
moved = project_cleanup.stage(root, pinned_path, token, "holding", moves["token"], journal)
```

The host checks the map and tree again. It moves up to 10,000 approved
files to opaque names without overwriting files. It never moves whole
directories or calls the Recycle Bin. Staging does not free disk space.
For an interrupted move use the original journal and approved plan with
`placement.apply(root, moves, moves["token"], journal, saved["rows"], [])`.
To reverse a completed move review
`placement.reverse_preview(root, moves, moved["targets"])` and apply that
plan with the updated targets. Stop on a collision or changed file.

## Verify ranked folders

For MCP-57 call `metadata.largest_files` on the same host with `explorer=true`
and a new private JSON `destination`. Windows Codex calls this server
`file_metadata`. Review skipped entries. Apply with `preview=false` and
the approved `expected_preview`. Keep the returned `manifest_sha256`
separate from the file. Use absolute local Path objects in the trusted host.

```python
plan = ranked_folders.preview(root, manifest, manifest_sha256, directory)
# Review the local targets, then approve the token on Windows.
receipt = ranked_folders.apply(plan, plan["token"])
```

Use the original scan root and a separate existing private output folder.
For a whole-volume ranking this folder can be under the scan root. The preview checks rank, parent, file identity and size. A placeholder
uses directory metadata only. A renamed parent requires a new ranking.
Each rank gets a unique link to its local containing folder. The host
checks the raw target and empty arguments before and after publication.
It never opens a link. If a shortcut already exists, use a new directory.
If publication stops partway through, keep the partial folder separate.

Only if the host already has an explicit share mapping for the scan root,
pass its UNC prefix as `share` to preview. The host returns optional
`unc_text` for display only. It never creates, probes or opens a share.
Administrative shares and remote shortcut targets are unsupported.

## Photo review across imports

Use the read-only functions in `photos.py` in the trusted local host.
Keep inputs, receipts and history private. Use a stable collection. Do
not run a writer during review. See [synthetic examples](test_photos.py).

1. Call `inventory(items)` with all relevant ZIP parts, including later
   sidecars. The host verifies every non-directory member by index, size
   and SHA-256. Keep the token and all rows. A title can suggest a link.
   Ambiguous links need review. A favorite applies to that exact frame.
2. Use the verified extraction workflow for local photo copies. Call
   `metadata.read_burst_manifest` with each occurrence ID as `source_id`.
   Collect every page. Call `bursts(records, members, prior)` with those
   results, the inventory rows and any prior approved keeper records
   (group ID, bytes and SHA-256). Inspect each hold. A proposal needs an
   explicit selection or camera primary and distinct frames. A name can
   flag a variant. It cannot select the keeper. Exact copies keep their
   own occurrences. Keep the complete report with the review decision.
3. For rendering evidence use
   `await photos.compare_page(host, pairs, offset=0, limit=2)`. Supply
   the same relative paths under matching server input roots. Each
   pair has left and right records with path and source_id. Follow
   next_offset. Check joined, both statuses and all reasons. The host
   joins metadata and VIPS results by ordered IDs, sizes and hashes.
   No similarity score or metadata comparison proves a conversion.
4. Use `decision(source, owner, scope, relation, approval=..., keeper=...)`
   only for an owner decision. Use the original inventory row as source.
   Supply the approval reference and the keeper ID, owner, root alias,
   relative path, bytes and SHA-256. Keep the returned event in the
   private append-only ledger. The digest binds all fields. It cannot
   authenticate an approval. Accept receipts only from trusted local
   records. These functions neither write the ledger nor recycle files.

Use one of these relationships.

- `equal` requires exact bytes.
- `conversion` requires a separate verified receipt in `proof`. Include
  kind, receipt_id, source and keeper byte identities, source_format and
  keeper_format. Both verified and metadata_checked must be true. Hold
  legacy pairs without that evidence.
- `burst` records different photographs. After explicit owner approval
  of a complete group snapshot, use
  `burst_proof(report, occurrence, approved_snapshot)` for each approved
  nonkeeper. The approved snapshot is the recorded `intake.identity(report)`.
  A group label alone cannot supply this approval.
- `restore` and `pin` hold a prior decision. Omit the keeper. For each
  change supply the prior decision ID as `previous`. Keep both events.

If a counterpart was recycled, pass its confirmed receipt as `retired`.
Include receipt_id, root, path, bytes and SHA-256. Keep interrupted or
unconfirmed retirements under `protected` until reconciled. Do not infer
a retirement from a missing file.

Call `review_zip(items, token, owner, scope, events, moves=moves)`. Include
all scoped events and ordered moves. Each move specifies target_id,
owner, bytes, sha256, root, before and after. Use after_root for a root
change. Supply protected versions and revived favorites as byte records
in `protected` and `favorites`. Include all sidecars as members with
their own decisions. Repeated imports reuse decisions only for matching
scope and exact source bytes. Check links and history. Source totals
count each occurrence. Keeper totals count each verified target once.

Retain the preview privately. Repeat the full call with the approved
snapshot in `expected` before considering ZIP retirement. Check
`eligible` again. Any hold, stale token or missing keeper stops the
review. The links record substitutions. They cannot recreate a missing
frame or the original encoding. Keep the ZIP for byte-exact recovery
unless an independent exact restore map covers those bytes.

## MCP-70 — Retry large movie metadata checks

Use `movie_review` with the private Python host. Keep source and record
artifacts from the verified intake manifest. Both files must be local and
readable by the metadata server. The adapter never requests hydration.
It accepts MOV and MP4. It does not create a record or change the source.

```python
from movie_review import legacy_hold, plan, review

caps = await host.call('metadata', 'capabilities')
fields = ['width', 'height', 'duration', 'capture_date']
# Use this import only for a confirmed old read_metadata size failure.
prior = legacy_hold(source, fields, 'read_metadata')
decision = plan(source, fields, caps, previous=prior)
if decision['status'] == 'ready':
    receipt = await review(host, source, record, fields, previous=prior)
```

- Supply the fields required by the existing intake check. Use one to
  eight distinct names. Use one native capability response to filter a
  queue. Planning does not read the files. Keep the earlier hold when
  the result is `skipped`. Retain the original reason and limit until
  a relevant change clears the block.
- For a confirmed old private record size failure, pass
  `preserve_metadata` or `verify_metadata_record` to `legacy_hold`.
  This imports the old 1 GiB threshold. The old field threshold was
  64 MiB. Do not import a generic timeout, header error or quality hold
  as a size failure. For new jobs, omit `previous` on the first check.
  Save the returned receipt privately. Supply it as `previous` for a
  capability retry with the same source, occurrence and field selection.
- If the private record is missing, use the normal separate preview,
  approval, apply and readback process. Never replay a write as a retry.
  Supply the verified record as an `Artifact`. The host checks both
  artifacts, the field evidence and the private record byte proof. It
  keeps a digest of the field evidence. Values stay private.
- A `hold` or `skipped` result gives no approval. This includes missing
  or conflicting fields, unknown boxes, timed tracks, stale files and
  unverifiable records. Reconcile the cause before any new check.
  `headers_verified` covers the requested headers only. In-band data
  remains unexamined. Keep the original at this stage. Continue all
  stream, quality, comparison, sidecar and retention checks separately.
  No result authorizes removal.
