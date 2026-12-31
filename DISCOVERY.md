# MCP-01 through MCP-03 and MCP-20 discovery

## Refresh the catalog

Use the archive environment. Set `REPOS` to the absolute path of the trusted
repository directory. Set `CATALOG` to a new absolute file path in a private
directory. Check the exit status before using the catalog.
`discover.py` writes a partial catalog if a server fails.

```sh
python discover.py "$REPOS" "$CATALOG" && python check_routes.py "$CATALOG"
```

The full catalog requires all six peers. A host job can select a subset.
Discovery starts metadata, GPX, FFmpeg, vips, Pandoc and mbox from each checkout's
`.venv`. It checks fresh processes. A client can still have cached schemas.
Use `python smoke.py` to check the archive server separately.

## December 30 verification

Fresh stdio sessions started with the seven registered WSL commands.
The checkout tests also opened all six peers on Windows and WSL.
The counts include root discovery. They describe the tested revisions.
Check the current client before relying on an operation.

| Server | Tools | Example |
| --- | ---: | --- |
| archive | 17 | `archive.run_extraction_job` |
| metadata | 27 | `metadata.query_sqlite` |
| gpx | 14 | `gpx.write_gpx` |
| ffmpeg | 19 | `ffmpeg.probe` |
| vips | 30 | `vips.get_info` |
| pandoc | 3 | `pandoc.list_pandoc_formats` |
| mbox | 7 | `mbox.inspect_eml` |

For an optional path handoff test, run `python fleet_smoke.py "$REPOS"`.
It uses synthetic files and the checkout interpreters. A successful test
does not establish access to other roots or refresh running clients.
Check `codex mcp list` or `claude mcp list` for client registrations.

## December 29 snapshot

The following table and installation notes record an earlier environment.
Use the fresh catalog for current paths and versions.

The findings and proposed registration changes below apply to the recorded
revisions and environments. Check current registrations before acting on them.

December 29 Windows and WSL main checkouts agreed. Both Windows registries and Python process paths use the ordinary repo environments. The VS Code user MCP file has no server entries. No archive registration was found. The numbers from initialize are SDK implementation versions. Only metadata returned an application version.

| Repository | Base | Windows tools | Windows SDK | WSL checkout SDK |
| --- | --- | --- | --- | --- |
| metadata_mcp | 7ab0782 | 20 (app 2.2.0) | 1.27.2 | fails to import yaml |
| gpx_mcp | 8073b54 | 12 | 1.30.0 | 1.30.0 |
| ffmpeg_mcp | e05a0aa | 18 | 1.27.2 | 1.27.2 |
| vips_mcp | e71d92f | 24 | 1.27.2 | 1.30.0 |
| pandoc_mcp | fdda1d7 | 2 | 1.27.2 | 1.27.2 |

Windows ExifTool 13.64, Pandoc 3.9.0.2, vips 8.18.7, FFmpeg and ffprobe 9.1, bsdtar 3.8.9. WSL ExifTool 12.76, Pandoc 3.1.3, vips 8.15.1, FFmpeg and ffprobe 6.1.1, GNU tar 1.35. No 7z command found.

ROUTING.md replaces only the local MCP section in the Windows home and Codex AGENTS files and Claude guidance. Keep unrelated sections.

WSL vips can list tools but the base environment lacks pyvips. Windows ffmpeg has SDK 1.27.2 and Pydantic 2.13.4, below the repository minimums of 1.30 and 2.14.4. Test a matching environment before rollout even though the existing interpreter passed the focused Windows smoke.

WSL Claude and Codex use missing .mcp-typed paths for metadata, vips and ffmpeg. On approval, prepare dependencies first and point both command and script at the ordinary repos, retaining existing root restrictions. Leave GPX and Pandoc as configured. Restart the corresponding servers and repeat discovery. Roll back both path changes together if discovery fails.
