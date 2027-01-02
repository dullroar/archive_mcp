"""Reviewed operations for the local host. Absence is a denial, including after upgrades."""
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class ToolPolicy:
    effect: str
    timeout_seconds: int
    private: bool = False

    @property
    def retryable(self):
        return self.effect == 'read'


# "preview" operations can publish on apply. They are never automatically retried.
# "private" flags sensitive evidence. All workflow data stays local.
def _registry():
    entries = {}

    def add(server, effect, names, seconds=1800, *, private=False):
        for tool in names.split():
            key = server, tool
            if key in entries:
                raise ValueError('duplicate_policy')
            entries[key] = ToolPolicy(effect, seconds, private)

    for server in ('archive', 'ffmpeg', 'metadata', 'gpx', 'mbox', 'pandoc', 'vips'):
        add(server, 'read', 'list_roots', 600, private=True)

    add('archive', 'read', 'capabilities list_archive_formats', 600)
    add('archive', 'read', '''
        compare_archives index_blogger_page inspect_archive inspect_manifest inventory
        list_members plan_extraction verify_extraction verify_files
    ''', 21600, private=True)
    add('archive', 'preview', 'convert_archive create_zip', 21600, private=True)
    add('archive', 'write', 'cache_extraction_plan extract run_extraction_job', 86400, private=True)

    add('ffmpeg', 'read', 'capabilities', 600)
    add('ffmpeg', 'read', 'list_media_formats probe')
    add('ffmpeg', 'write', '''
        burn_subtitles compress_video convert_audio convert_video create_contact_sheet
        create_waveform extract_audio extract_subtitles generate_thumbnail join_clips
        normalize_audio remux_video resize_video rotate_video split_audio_channels
        trim_media trim_silence
    ''', 7200)

    add('metadata', 'read', 'capabilities version', 600)
    add('metadata', 'read', '''
        audit_metadata audit_sensitive_metadata compare_metadata compare_photo_metadata
        find_inconsistent_metadata find_missing_metadata inspect_container inspect_file
        inventory_document_metadata inventory_suffixes query_sqlite read_burst_manifest read_date_manifest
        inventory_webp_source verify_metadata_record verify_webp_metadata
        read_document_attributes read_metadata search_landmarks
    ''', private=True)
    add('metadata', 'preview', '''
        apply_metadata_manifest copy_metadata export_metadata_csv largest_files preserve_metadata
        normalize_metadata_dates set_author set_copyright set_description set_gps
        strip_metadata transfer_webp_metadata write_metadata
    ''', 7200, private=True)

    add('gpx', 'read', 'capabilities', 600)
    add('gpx', 'read', '''
        aggregate_gpx compare_gpx inspect_gpx summarize_gpx summarize_timing validate_gpx
    ''', private=True)
    add('gpx', 'write', '''
        export_elevation_profile export_laps_csv export_points_csv export_segment_csv
        export_summary_csv export_waypoints_csv write_gpx write_kml
    ''', 3600, private=True)

    add('mbox', 'read', 'capabilities', 600)
    add('mbox', 'read', 'inspect_eml inspect_mbox', 3600, private=True)
    add('mbox', 'write', 'export_attachment export_eml export_metadata_csv', 3600, private=True)
    add('mbox', 'write', 'export_review_index', 86400, private=True)

    add('pandoc', 'read', 'capabilities list_pandoc_formats', 600)
    add('pandoc', 'write', 'pandoc_convert', 3600)

    add('vips', 'read', '''
        capabilities compare_renderings get_info image_histogram list_image_formats verify_decode
    ''')
    add('vips', 'read', 'verify_webp_pixels', private=True)
    add('vips', 'preview', 'prepare_image_batch review_images', 7200)
    add('vips', 'write', '''
        adjust_tone compose_overlay convert_color_profile convert_image create_contact_sheet
        crop_image denoise_image extract_page flatten_alpha flip_image make_image_pyramid
        make_mask make_tiled_tiff pad_image preflight_publish recover_preview resize_image
        rotate_image sharpen_image split_channels strip_icc thumbnail trim_border
    ''', 7200)
    return MappingProxyType(entries)


REGISTRY = _registry()
ALLOWED = MappingProxyType({
    name: frozenset(tool for server, tool in REGISTRY if server == name)
    for name in sorted({key[0] for key in REGISTRY})
})
# Compatibility for callers that display the original name-only set.
READS = frozenset(tool for (_, tool), policy in REGISTRY.items() if policy.retryable)
