# archive_mcp

This local MCP server converts archives and inspects ZIP, ZIP64, 7z and TXZ files over stdio. It plans extraction,
writes derivatives and verifies the files and ledger after a restart. The ZIP
tools cover MCP-04 through MCP-07 and MCP-16 through MCP-20. The separate
[host adapters](HANDOFF.md) support review and approved moves.

Run in a private, access-controlled workspace. Never point this prototype at
backups. The server has no delete, overwrite, retirement, shell or network tool.

See [verification stages and fixture commands](ROADMAP.md) for scope and deferred work.

## Choose a workflow

| Goal | First call | Next step |
| --- | --- | --- |
| Convert or unpack an archive | `archive.list_archive_formats` | [Preview and verify a derivative](#convert-archives-and-extract-folders) |
| List 7z, TXZ and ZIP members | `archive.list_members` | [Page a read-only inventory](#page-a-read-only-inventory) |
| Review a large ZIP | `archive.cache_extraction_plan` | [Review pages and resume a job](#page-large-zip-plans) |
| Review Takeout photos | `archive.list_members` in albums mode | [Check bursts, renderings and keeper links](HANDOFF.md#photo-review-across-imports) |
| Check loose copies | `archive.verify_files` | [Compare against a manifest](#verify-loose-files-against-a-review-manifest) |
| Check a saved article | `archive.index_blogger_page` | [Compare page versions in the private host](HANDOFF.md#private-container-and-project-recovery) |

## Candidate setup

Use Python 3.12–3.14 for a local checkout. The Linux and Windows storage
checks use 3.12. Create a fresh environment and use its interpreter.

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m unittest -v
.venv\Scripts\python smoke.py
```

For WSL use python3 and .venv/bin/python. Smoke tests use synthetic temporary roots, including a second stdio process for restart. No registration is needed. See [discovery](DISCOVERY.md) for the existing fleet.

For a restricted deployment, register one stdio server named archive. This Windows example restricts both roots. In Codex use the same command and args in mcp_servers.archive and the environment values in mcp_servers.archive.env. Substitute real absolute paths locally. Use an existing private output directory. Keep configured roots disjoint. Omit both variables for dynamic local storage.

```json
{
  "archive": {
    "command": "C:/checkout/archive_mcp/.venv/Scripts/python.exe",
    "args": ["C:/checkout/archive_mcp/server.py"],
    "env": {
      "ARCHIVE_INPUT_ROOTS": "{\"intake\":\"C:/scratch/input\"}",
      "ARCHIVE_OUTPUT_ROOT": "C:/scratch/output"
    }
  }
}
```

Restart the server process and refresh tool discovery. Check for 17 tools.
Call `archive.capabilities` for the application version (0.8.0). The version
in the MCP initialization response identifies the SDK. To roll back, remove
only the new registration and restart. Leave sources and derivatives in place.

## Build a local trip archive

Start with local copies of OneDrive files, a DOCX export from Google Docs
and a Google Takeout ZIP of Google Photos. The servers work on local files.
They do not sign in to cloud accounts or sync them.

Register the servers you need as separate stdio entries in one MCP host.
Use each project's setup instructions. The host calls the tools in sequence
and passes file paths between them. Keep originals, extracted files and
derivatives in separate directories. Check each server's permitted roots with
`list_roots` where available. For example, the ZIP output directory must be
within the photo server's input roots for it to read extracted photos.

| Server | Role in the archive |
| --- | --- |
| `archive_mcp` (this server) | Review a ZIP extraction plan, then extract and verify the selected files. |
| [metadata_mcp](https://github.com/dullroar/metadata_mcp) | Inspect files and compare selected metadata before and after conversion. |
| [pandoc_mcp](https://github.com/dullroar/pandoc_mcp) | Convert a travel journal from DOCX to Markdown. |
| [vips_mcp](https://github.com/dullroar/vips_mcp) | Make photo thumbnails and check their dimensions and orientation. |
| [ffmpeg_mcp](https://github.com/dullroar/ffmpeg_mcp) | Probe video and audio files and make viewing or listening copies. |
| [gpx_mcp](https://github.com/dullroar/gpx_mcp) | Validate GPX tracks and summarize distances and times. |
| [mbox_mcp](https://github.com/dullroar/mbox_mcp) | Inspect a limited set of messages from a Takeout mailbox and export selected mail locally. |

For a Takeout ZIP, use the [intake steps](#intake) below. Keep the ZIP and
`ledger.jsonl`. Pass only verified paths to the next server. For example,
call `file_metadata.inspect_file` on an extracted photo. Read the fields
you need with `file_metadata.read_metadata`. Use `vips.thumbnail` to make
a separate copy. Check its dimensions with `vips.get_info`. Repeat both
metadata calls on the copy and compare the fields. The [Python host](HANDOFF.md)
uses `metadata` for the registered name `file_metadata`.

For Takeout mail, use the [mailbox handoff](HANDOFF.md#takeout-mail).
It shows how to add the optional `mbox` client to this repository's Python host.

## Host tools for project and storage review

Use [project cleanup](HANDOFF.md#review-rebuildable-project-files) to protect
shared copies, apply holds and restore retained paths. Use [ranked folders](HANDOFF.md#verify-ranked-folders)
to turn a private Metadata ranking into verified local Explorer shortcuts.
These operations run in the trusted host. Neither adds a server deletion tool.

## Page a read-only inventory

Call `inspect_archive` for one file. Use `list_members` for one to 32
independent files. Archive 0.8.0 recognizes ZIP, ZIP64, 7z and XZ-compressed
TAR by content. This includes `.txz` and `.tar.xz`. A standalone XZ stream
returns `standalone_xz`. Use `convert_archive` for a separate derivative.

```json
{"items":[{"id":"a","path":"old.7z"},{"id":"b","path":"new.txz"}],"mode":"hash","limit":200}
```

Repeat the same items, order, roots, options and mode. Set `start` to
`next` and pass the returned `inventory_digest` until `next` is null.
Only the latest inventory stays in memory for 15 minutes. This includes
a single-file inspection that you can continue in `list` mode. A new scan
without the digest replaces it. If you get `stale_inventory`, restart
at zero. The digest identifies a snapshot. It grants no write access.

Check each entry in `archives` for the container SHA-256, byte count,
format, compression, entry count, `complete` and `reasons`. Member rows
include the original `name`, zero-based `ordinal`, `safe_path`, kind,
size, timestamp, checksum and `issues`. Null means unavailable. For
example, libarchive does not give this reader a per-file packed size
or codec for solid 7z. Use `list` to read names. Only `hash` reads each
regular file to compute SHA-256. Check `bytes_read_for_hash` on each
row and require `complete` and `content_verified` before comparison.
Keep every page together. See [project review](HANDOFF.md#review-project-versions).

The scan uses no extraction directory, passwords or cloud hydration.
It reads one container level. Limits are 50,000 entries per file,
100,000 per batch, 128 path components, 64 GiB per input, 64 GiB
expanded per batch, a 56 MiB report budget, 768 MiB per worker and
120 seconds for the worker batch. A page holds up to 200 rows. Check
partial results for duplicate or unsafe names, links, split volumes,
encryption, damage and limits. Run `python perf_inventory.py` to check
55,107 synthetic members across 14 7z and six TXZ files.

## Intake

1. Call `capabilities`. Use `inventory` on a stable directory. Pass `next` as
   `after`. Start again if the tree changes. Use absolute paths or literal
   relative paths with forward slashes. Omit `root` for the default directory
   or select a configured alias. Supply items such as
   `{"id":"part-1","root":"intake","path":"example.zip"}`. Keep IDs unique
   and opaque.
   - Page `inspect_manifest` with the same ordered items. Pass `next` as
     `start`. Keep the `manifest` digest to identify the ordered inputs.
     It stays the same when only file contents change.
   - Set `hashes=true` to include a SHA-256 digest in each successful row
     and its revision. For a new scan, use the same `hashes` setting and
     pass prior revisions by ID in `previous`. Review changed files again.
2. Use `inspect_archive` to identify the container. Pass independent parts
   to `list_members`. Set `mode` to `list` for ordinal records, `hash` for
   verified bytes, `albums` for candidate JSON links or `routes` for nested
   GPX and KML. Only ZIP supports albums, routes, comparisons and the
   extraction plan in steps 3 and 4. Treat names as untrusted data. Keep full results local.
   Check errors and per-row status before using results. `compare_archives`
   also accepts loose inputs. A repeated byte count does not imply
   reclaimable space.
3. Call `plan_extraction` with `items` and optional occurrence IDs in
   `selected`. Set `routes=true` for nested route exports. Review every page,
   rejected entry, path mapping and total uncompressed bytes. The estimate
   excludes filesystem overhead, the ledger and private scratch space.
   If the plan rejects an entry, select a safe subset and review a new plan.
4. Pass the same items, selection, route setting, input and output roots
   and approved token to both `extract` and `verify_extraction`. The token
   binds both locations. The server rehashes the sources and recomputes
   the plan. It writes a separate job directory and rejects sources in it.
   Each `extract` call creates at most `limit` new member files. Repeat
   while the status is `paused`. When it is `verified`, call
   `verify_extraction` and keep `ledger.jsonl` with the output. Do not
   retire a source on this evidence alone.

### Recover Takeout album names with a trailing space or period

For a Google Photos album directory with a trailing space or period, use
one ZIP and select only the affected occurrence IDs. Review a separate
`archive.plan_extraction` with `recover_album_spaces=true` or
`recover_album_periods=true`. Use one flag per plan. Leave `routes` off.
The cached plan and job tools do not accept these flags.

Check the original names and the proposed `member-<id>.bin` paths.
Stop if the plan rejects any entry. After approval, repeat the flag,
selection and roots with the token in `archive.extract` and
`archive.verify_extraction`. Keep the ledger for the original names.

## Verify loose files against a review manifest

Call `verify_files` with up to 10,000 ordered items. For example, this
item checks a three-byte file that contains `abc`.

```json
{"items":[{"id":"post-a","root":"intake","path":"pages/month.html",
"expected_size":3,"expected_sha256":"ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"}]}
```

Use unique opaque IDs, root-relative paths and lowercase SHA-256 hex.
The tool checks policy for each row. It reads each stable path at most
once per call. It skips hashing for a size mismatch. Each row has an ID
and a status. Check for `match`, `size_mismatch`, `digest_mismatch`,
`changed_during_read`, `missing`, `denied`, `online_only` or `read_error`.
Only `match` confirms the expected bytes. The tool leaves the ledger intact.

Set `limit` to 1 through 300 (default 300). Pass `next` as `start` with
the same items and roots until `next` is null. Check that `manifest`
stays the same. Each call reads fresh evidence. Restart if the tree
changes. Online-only files stay unopened by default.

## Review a saved Blogger page

Use [index_blogger_page](HANDOFF.md#review-individual-blogger-posts) for
a local article index. Compare selected posts by permalink, text and media.
The tool returns review evidence. It leaves the HTML and decisions intact.

## Limits

- Single-volume stored and deflated ZIP and ZIP64. The reader uses CPython's private end-record parser. No encrypted, split-volume or self-extracting support. Use create_zip for new archives. In-place edits are unavailable. Package members stay opaque. Nested route containers need a .zip or .kmz name. No full archive payloads are returned.
- Metadata in the ledger includes DOS timestamp fields and Unix modes. No executable permissions or original timestamps are applied. Project trees with overlong paths use a compact group with hashed filenames. The ledger preserves original hierarchy. Case and normalization collisions keep separate identities.
- Use stable trusted root directories with no concurrent writers. Path checks reject links and junctions but do not provide an OS sandbox against hostile directory swaps. A process kill can leave an unlinked-from-the-ledger staging file. Review scratch locally. No automatic cleanup of unknown files.
- Synchronous calls rescan inputs on each page or resume. Root walks allow 10,000 entries, depths through 64. No background tasks. Large selections may reach the result cap or client deadline. The server does not guarantee delivery of arbitrarily large duplicate groups. No backup-scale or live collection trials.

## Local storage

Use `list_roots()` to discover the permitted input and output directories.
Relative paths start at the user profile unless the host sets narrower roots.
Pass absolute local paths or set `input_root` and `output_root` for one call.
A selected directory must exist. It restricts absolute paths on that call too.
Use paths native to the server. Use forward slashes under WSL.

The defaults include local temporary directories, AppData and mounted removable
or USB storage. The server checks mounts again on the next call. It does not mount
devices. A directory under /media or a non-system drive letter alone grants no access.
Network shares, mapped drives, redirecting Windows reparse points, system files
and known credential locations are denied. Keep the workspace free of concurrent
writers. These checks do not isolate the process from other local programs.

- Set `include_hidden=true` for hidden items. Protected paths stay blocked.
- Set `allow_appdata_write=true` for AppData destinations outside temporary folders.
- Set `allow_hydration=true` only for exact online-only files. The limit is 256 MiB
  of declared file sizes per request. Scans do not hydrate placeholder files.
- To enable Windows paths in WSL, the host sets `MCP_WSL_WINDOWS_PYTHON` to an
  absolute WSL path to a trusted native Windows Python 3 executable. The server
  queries local drive types and Windows attributes through that interpreter.
  If the probe fails, Windows paths remain unavailable.

The versioned policy ships as `mcp_fs_policy.py` and `mcp_windows.py` with a
shared conformance suite. Check each server's grants with `list_roots`.
Servers with the same policy version can report different diagnostics.
For example, Archive can report an empty or unavailable drive inventory.

## Convert archives and extract folders

Call `list_archive_formats` for the installed readers, writers and compression
layers. The ZIP workflow above still provides selection, ledgers and resume.
For other containers or a full conversion, use `convert_archive`.

1. Choose disjoint roots with `list_roots`. Preview a conversion using a new
   output name. For example, convert a compressed tar file to 7z.

   ```json
   {"item":{"id":"trip","root":"intake","path":"trip.tar.bz2"},"destination":"trip.7z","to":"7z"}
   ```

2. Follow `next` as `start`. Review member names, sizes, hashes and the loss
   policy. Repeat the call with the same inputs, the approved `token` and
   `start=0`. The server checks every staged file or reopens the new archive
   and compares the complete manifest before publication.
3. To unpack instead, use `"to":"folder"` and a new folder name. Pass the
   verified output and relative member name to a peer such as
   `ffmpeg.probe` or `gpx.inspect_gpx` under its permitted input root.

Use ZIP, tar, 7z or cpio with up to three compression layers. Examples
include `tar.gz`, `tar.bz2`, `tar.xz`, `tar.zst` and `zip.gz.bz2`. The last
layer is outermost. A bare `gz`, `bz2`, `xz` or `zst` output takes one
regular file. Its new stem supplies the uncompressed name. Nested member
archives stay intact. RAR, RAR5 and CAB are input only when available.
Check discovery for native support. A reader can reject individual methods.
Use a current system libarchive on Linux or the system archiveint DLL on
recent Windows. Set LIBARCHIVE to a trusted absolute library path for a
different installation. Python 3.12 and 3.13 use the Zstandard backport.

Keep originals. This operation preserves regular file bytes, names and empty
folders. It discards permissions, timestamps, ownership and archive comments.
It rejects links, devices, encrypted entries, split volumes, unsafe names and
case collisions. ZIP entries must use store or deflate. Allow private scratch
space for compression layers, staged files, the output and verification.
Preview can temporarily decompress layers. Each call reads the entire input.
Use a stable private workspace. Do not use this as a backup replacement.

## Create a ZIP

Call `create_zip` with a new ZIP filename in `destination` and a list of
`items`. Each item has an ID, an authorized source path, an optional root
alias and a relative member name. For example, use this preview request.

```json
{"items":[{"id":"track","path":"trip.gpx","member":"maps/trip.gpx"}],"destination":"trip.zip"}
```

Review the selection. Repeat with the returned `token`. The tool rechecks
the exact inputs and verifies the staged members before publication.
Keep the source. This is a content package. It does not copy file metadata.

## Local host adapters

See [Archive review and workspace handoff](HANDOFF.md) for MCP-27 through
MCP-41. These Python adapters run in the trusted local host. They add no
remote move, retirement, OCR or inference tools to the ZIP server.

## Development

See the [document index](docs/README.md), [agent contract](AGENTS.md) and
[plan runner guide](docs/ralph-looper.md). Use Python 3.12 for the archive
tests. Install `requirements.txt` in `.venv`. Keep the controls environment
separate. The first context check installs the pinned controls.

```sh
python3 scripts/build_indexes.py --check
python3 scripts/check_context.py
python3 scripts/plan_preflight.py --all
.venv/bin/python -m unittest -v
.venv/bin/python smoke.py
```

The [full gate](AGENTS.md#local-and-hosted-verification) also runs the repository
tests in `tests/`. The storage workflow tests Linux and Windows. To check the
standalone server with synthetic inputs in the Python 3.15 container, run
these commands.

```sh
docker build -t archive-mcp .
docker run --rm --network none archive-mcp python smoke.py
```

## License

[MIT](LICENSE)

## Check all seven servers

With all six trusted peer checkouts and their virtual environments installed,
run `python fleet_smoke.py /path/to/repos` with the Archive interpreter.
This optional test unpacks a synthetic ZIP and passes local paths over stdio.
It checks mail, image, audio, SQLite, document and route results. It uses
temporary folders and requires no personal files or client registration.

## Page large ZIP plans

Use `cache_extraction_plan` for ZIPs with many members. This opt-in preview
stores private names and hashes in a new `plan-<plan_id>` directory under
the output root. The plan lasts 24 hours and holds up to 128 MiB of rows.
Keep the output root private. Retain source files and ledgers separately.
Remove expired plan caches only after checking that no client needs them.
For a preview without a persistent cache use `plan_extraction`.

1. Pass the ordered `items` and any `routes` and `selected` options.
   Follow `next_cursor` as `cursor` until null. Each page has up to 200 rows.
   Keep the roots, path policy, items and options identical on all calls.
2. Review the whole plan. Pass the `plan_id`, approved `token` and the same
   request to `run_extraction_job`. Set `action` to `apply`. The default
   processes up to 50,000 entries. Set `batch_size` to pause after a
   smaller number of new files. Repeat to resume. Existing files must match.
3. Use `action=progress` to count verified outputs without reading member
   streams. Use `action=verify` to recheck sources, derivatives and ledger.
   Rebuild and review the plan if the source or policy changes or the plan
   expires. No action replaces an edited derivative.

Run `python perf_jobs.py` to measure a synthetic 32,679-member plan.
