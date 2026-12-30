# Local MCP Servers (Mandatory Tooling)

Use the registered local server first. Check tools/list before use. Report a missing capability before using a fallback. Keep originals and derivatives separate. Never overwrite or strip an original. Verify output properties and metadata. Do not upload local files for conversion. Prefer a typed batch when available.

Windows Claude and Codex use local stdio. The client sets the working directory. A missing root setting can therefore point at the chat directory. Never expand the authorized roots to make a job work. Use the tool reference in each checkout for field and format restrictions. Confirm versions by discovery after restarting the server.

| Server | Tool | Input | Batch | Limit or action |
| --- | --- | --- | --- | --- |
| file_metadata | inspect_file | path | exact | Inspect first. Use a root-relative path. The 2.2.0 content limit is 64 MiB. |
| file_metadata | read_document_attributes | path | exact | Markdown or HTML up to 2 MiB. |
| file_metadata | read_metadata | path | exact | Select canonical fields. Check unavailable fields. |
| file_metadata | audit_metadata | directory | directory | Follow next_cursor. Depth 0–2, 100 files per page, 500 entries. |
| file_metadata | query_sqlite | path | exact | Omit SQL for schema. Read a closed snapshot. |
| file_metadata | inspect_container | path | exact | Check the signature and PDF parsing before OCR. |
| file_metadata | largest_files | directory | directory | Rank without content reads. Preview a private manifest. |
| mbox | inspect_eml | path | exact | Identify attachment indices without exposing names. |
| mbox | export_attachment | path | exact | Use the EML ID and a new output path. Inspect the result. |
| gpx | write_gpx | paths | list | Write one private geometry derivative from KML or GPX. |
| file_metadata | write_metadata | source | exact | Preview. Apply with the token to a new destination. Read back. |
| file_metadata | copy_metadata | source | exact | Check the donor and preview before applying. |
| file_metadata | apply_metadata_manifest | records | list | Up to 25 edits with preview. |
| mbox | inspect_mbox | path | exact | Inspect one local mailbox a page at a time. Omit top_n to keep addresses private. |
| mbox | export_metadata_csv | path | exact | Use a new private CSV per page. |
| mbox | export_eml | path | exact | Use a source ID and byte offset from the CSV. Export one message to a new private file. |
| gpx | inspect_gpx | paths | list-glob | Inspect first. Up to 200 files, wildcards in the filename only. |
| gpx | validate_gpx | paths | list-glob | Check per-file results. Use absolute authorized paths. |
| gpx | summarize_gpx | paths | list-glob | Request route or track data. |
| gpx | summarize_timing | paths | list-glob | Use UTC and report gaps. |
| gpx | aggregate_gpx | paths | list-glob | Set object_kind. |
| gpx | compare_gpx | path_a | exact | Supply a second exact path in path_b. |
| gpx | export_points_csv | paths | list-glob | Keep coordinates local. Use an existing output parent and a new filename. |
| ffmpeg | probe | input | glob | Probe large local files. Check detection_partial. Use root-relative paths. Last component only, 16 matches, 4096 entries. |
| ffmpeg | convert_audio | input | glob | Use a profile. Supply an existing output directory for a glob. |
| ffmpeg | convert_video | input | exact | Use a named profile. |
| ffmpeg | extract_audio | input | exact | Verify with probe. |
| ffmpeg | generate_thumbnail | input | exact | Verify dimensions. |
| ffmpeg | join_clips | input | list | Supply 2–8 paths in order. |
| vips | get_info | input_path | glob | Inspect dimensions and orientation first. Use root-relative paths. Last component only, 32 matches, 4096 entries. |
| vips | resize_image | input_path | glob | Use scale_percent or fit. Name the derivative. |
| vips | convert_image | input_path | glob | Verify output with get_info. |
| vips | thumbnail | input_path | glob | Use for previews. |
| vips | create_contact_sheet | input_paths | list | Up to 32 explicit paths. |
| vips | prepare_image_batch | input_directory | directory | Use dry_run first. |
| pandoc | list_pandoc_formats | - | none | Check supported document formats first. PDF input needs another reader. |
| pandoc | pandoc_convert | source | glob | Use absolute paths. For file globs set source_is_file and a directory output_file. Preflight same-stem collisions. |

Metadata, vips and ffmpeg use separate input and output root settings and reject traversal. GPX uses GPX_MCP_INPUT_ROOTS and GPX_MCP_OUTPUT_ROOTS. Use export_summary_csv, export_waypoints_csv, export_segment_csv, export_elevation_profile or export_laps_csv for other GPX exports. No GPX export exceeds 200 files. Do not send private coordinates to the model.
