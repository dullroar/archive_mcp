# Verification stages

Use synthetic data under separate roots. Leave any retirement step outside the server. Each new adapter must pass the existing traversal, link, path collision, expansion, partial write, mutation, interruption and readback fixtures. Never advertise a loader as an available decoder until it processes a test payload.

The stages below describe the original verification goals. For current
reader and writer directions use `archive.list_archive_formats`. Tests
cover ZIP, tar, 7z, cpio, gzip, bzip2, XZ and Zstandard conversions.
They do not establish support for every historical method or variant.
Keep the [conversion workflow](README.md#convert-archives-and-extract-folders)
separate from [resumable ZIP extraction](README.md#page-large-zip-plans).
An installed reader can still reject a specific file.

| Stage | Scope | Verification target |
| --- | --- | --- |
| MCP-17 A | Stored and deflated single-volume ZIP and ZIP64 | Force ZIP64 structures in a small fixture. Confirm real large-file and multilingual behavior separately. |
| MCP-17 B | tar with ustar, PAX and GNU variants, then gzip, bzip2, xz, LZMA and compressed tar | Reject devices, links and escaping paths. Bound every layer including sparse files. Test bad checksums, truncation, trailing streams and metadata precision. Distinguish unsupported legacy bzip. |
| MCP-17 C | Solid 7z, split volumes and encryption | Test missing volumes, unavailable credentials, solid-block limits and cancellation. Use a local secret reference. Never accept passwords in arguments. |
| MCP-17 D | Zstandard, LZ4, Unix compress, RAR, RAR5, CAB, cpio, ar, ISO, WIM, XAR, LHA, DEB and RPM | Verify each local backend and license. Probe the format from content. Keep package boundaries. Test an unavailable codec and mixed nested formats. |
| MCP-17 E | Creation, compression settings and metadata CRUD | Repack to a new path. Dry-run exact changes and warn about signatures. Compare opaque fields, names, streams, permissions, timestamps, owner IDs and comments after every operation. Verify reproducibility and interruption before considering replacement. |

## Host contract

The [policy registry](tool_policy.py) covers 123 operations on seven servers.
Discovery reports new names in `unclassified` and denies them until review.
Compare the live names with the registry after a server upgrade. The public
name `file_metadata` maps to `metadata` in this Python API. Keep all data
local. The private flag identifies tools that need extra care in reports.

The host selects a deadline for each call. The default budgets range from
10 minutes for discovery tools to 24 hours for large ZIP jobs and mailbox
indexing. Media operations get up to two hours. A trusted caller can supply
`call_timeouts={('ffmpeg', 'convert_video'): 14400}` to `Host` in seconds
(1 through 604800). Native tool limits still apply. A timeout can leave
partial output. Inspect the output before a manual retry. An automatic
retry can only invoke read operations, including inside compound adapters.
Policy and timeout changes invalidate prior receipts for the affected fleet.

Run `python verify_registry.py /path/to/repos` with the archive interpreter.
It checks all seven live tool lists and exits with an error for either
missing or unclassified tools. The default interpreter is in each sibling
repository's `.venv`. Use an absolute `ORCHESTRATOR_FFMPEG_PYTHON` or the
equivalent variable for another server to select a different interpreter.

MCP-19 JSON v1 uses the closed models in host.py. Generate JSON Schema with
`Manifest.model_json_schema()`. Only the trusted host maps a step ID to an
adapter. The manifest cannot supply a command, network target or arbitrary
tool arguments. A referenced artifact requires a configured root and matching
bytes. Keep state, vectors, point exports and preview pages private. The SDK
negotiates the protocol. The host provides scheduling, cancellation between
steps, and verification. See the [MCP tools contract](https://modelcontextprotocol.io/specification/2026-07-28/server/tools).

The fixture is a composition example for local clients. It uses aggregate steps
with fixed subcalls and a digest of the whole discovered fleet. Resume can
reuse a completed step after verification. A partial write inside a step can
require a new private job directory. A changed artifact stops reuse. No
claim of general-purpose crash recovery or conformance to a particular
negotiated MCP release is made.

## Visual adapter

MCP-23 accepts caller-supplied vectors for a specific model revision and
vocabulary. The fixture uses synthetic vectors and CPU cosine scores.
Histogram fallback measures exposure similarity only. Neither fixture proves
semantic accuracy. Keep source bytes, memberships, recodes, scene similarity,
visits and human annotations separate. The local HTML review export includes
source IDs, digests and warnings. No face inference, uploads or relocation.

## Synthetic test entry points

Run in the archive checkout with Python 3.12 or newer.

- `python -m unittest -v` and `python smoke.py` run the local tests and stdio replay.
- `python fixture.py <trusted-repos>` runs this checkout and the five sibling
  servers under `<trusted-repos>`. For each sibling, the fixture looks for
  the interpreter in `.venv-astra` first, then `.venv`. Check the dependencies
  in the environment it selects.
- Add `<work-root>` as the second argument to use
  `<work-root>/<repo>/astra/worktrees/intake/server.py` for metadata,
  Pandoc, FFmpeg and vips. The interpreters still come from the sibling
  checkouts. Only this mode runs `member_dates` and `batch_fixture`.
- With the vips test interpreter, run `python visual_fixture.py <candidate-vips>`. For the Windows volume fixture install pillow-heif 1.9.0 in an isolated vips test environment, then run `python volume_fixture.py <candidate-vips>`. The HEIC fixture uses its local encoder. The peak is for the client process only. The corpus deliberately reuses eleven distinct images. Do not extrapolate to distinct masters.
