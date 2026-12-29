"""Local review adapters. Never move, replace or delete source files."""
from dataclasses import dataclass
from pathlib import Path

from host import Artifact, Frame, Host, Manifest, Step, artifact, contract
from intake import MAX_INPUTS, component, digest, identity, locate, require
import mcp_fs_policy as fs


def _checked(root, name):
    require(type(name) is str, 'unsafe_path')
    for part in name.split('/'):
        component(part)
    fs.check(root / name)
    return locate(root, name)


async def video_thumbnail(host: Host, source: Artifact, output: str, seconds: float):
    """Run a single resumable step in a shared private job root."""
    require(source.root == 'job' and output.lower().endswith('.jpg'), 'thumbnail_paths')
    root = host.roots['job']
    _checked(root, source.path)
    component(output)
    fs.check(root / output, output=True)
    require(type(seconds) in (float, int) and 0 <= seconds <= 1800, 'timestamp')
    args = dict(input=source.path, output=output, timestamp_seconds=seconds)
    sid = 'frame-' + identity([args, source.occurrence])[:32]
    require('vips' in host.clients, 'missing_server')
    contract(host.clients, 'vips', 'verify_decode')
    version, schema = contract(host.clients, 'ffmpeg', 'generate_thumbnail')
    step = Step(id=sid, server='ffmpeg', tool='generate_thumbnail', inputs=['video'], depends=[],
                role='preview', version=version, schema_digest=schema)
    plan = Manifest(steps=[step], artifacts={'video': source}, policy_digest=host.policy)

    async def generate(h, step, refs):
        result = await h.call('ffmpeg', step.tool, **args, input_root=str(root), output_root=str(root))
        require(isinstance(result.get('actual'), dict) and isinstance(result.get('requested'), dict)
                and 'timestamp_seconds' in result['requested'] and 'output' in result
                and {'timestamp_seconds', 'width', 'height'} <= result['actual'].keys(), 'frame_evidence')
        actual = result['actual']
        frame = Frame(requested_seconds=result['requested']['timestamp_seconds'],
                      actual_seconds=actual['timestamp_seconds'], width=actual['width'], height=actual['height'])
        require(result['output'] == output and frame.requested_seconds == seconds
                and frame.actual_seconds + 1e-6 >= seconds, 'frame_time')
        _checked(root, output)
        obj = artifact(h.roots, 'job', output, 'image/jpeg', step.id, source.occurrence)
        facts = await h.call('vips', 'verify_decode', input_root=str(root), input_path=output)
        require(facts['preservation_ok'] and facts['mime_type'] == 'image/jpeg'
                and (facts['width'], facts['height']) == (frame.width, frame.height), 'frame_readback')
        source.verify(h.roots)
        obj.frame = frame
        return [obj]

    require(not host.cancelled, 'cancelled')
    await host.run(plan, {sid: generate})
    receipt = host.receipts[sid]
    require(receipt['status'] == 'verified', receipt.get('error', 'thumbnail_failed'))
    return receipt


async def sparse_review(host, records, directory, prior=None, *, start_index=0, width=256):
    """Use verified previews only after an authorized HEIC decoder failure."""
    root = host.roots['job']
    require(not host.cancelled, 'cancelled')
    require(1 <= len(records) <= 32 and len({r['id'] for r in records}) == len(records)
            and all(r['root'] == 'job' for r in records), 'selection')
    report = await host.call('vips', 'review_images', input_paths=[r['path'] for r in records],
                             output_directory=directory, input_root=str(root), output_root=str(root),
                             start_index=start_index, width=width, dry_run=False)
    require([row['index'] for row in report['results']] == list(range(start_index, len(records))), 'order')
    for row in report['results']:
        item = records[row['index']]
        sid = row['target_id'] = item['id']
        if row['status'] != 'error' or row.get('reason') not in ('decoder_unavailable', 'unsupported_profile'):
            continue
        if row.get('code') not in ('unsupported_capability', 'native_failure'):
            continue
        cached = (prior or {}).get(sid)
        if not cached:
            row['prior_preview'] = 'missing'
            continue
        try:
            require(Path(row['input_root']) == root and row['input_path'] == item['path'], 'wrong_source')
            sha = digest(_checked(root, item['path']))
            require(cached['id'] == sid and cached['status'] == 'successful'
                    and sha == item['sha256'] == row['source_sha256'] == cached['source_sha256'], 'stale')
            name = cached['output']
            path = _checked(root, name)
            require(path.stat().st_size <= 8 * 1024**2 and digest(path) == cached['sha256'], 'stale')
            result = await host.call('vips', 'verify_decode', input_root=str(root), input_path=name)
            require(result['preservation_ok'] and result['mime_type'] in ('image/png', 'image/jpeg')
                    and 0 < min(result['width'], result['height'])
                    and max(result['width'], result['height']) <= width, 'invalid_preview')
            require(digest(_checked(root, name)) == cached['sha256']
                    and digest(_checked(root, item['path'])) == sha, 'changed')
        except (OSError, KeyError, TypeError, ValueError, TimeoutError):
            row['prior_preview'] = 'rejected'
            continue
        row.update(prior_preview='verified', preview=dict(provenance='prior', target_id=sid, output=name,
                   source_sha256=sha, sha256=cached['sha256'], width=result['width'], height=result['height']))
    return report


@dataclass(frozen=True)
class Target:
    target_id: str
    path: str
    sha256: str
    number: int
    group: str | None = None


@dataclass(frozen=True)
class Selection:
    """Trusted selection. The page exports a complete snapshot of current choices."""
    root: Path
    targets: tuple[Target, ...]
    choices: frozenset[str]

    def __post_init__(self):
        require(isinstance(self.targets, tuple) and isinstance(self.choices, frozenset)
                and 0 < len(self.targets) <= MAX_INPUTS and self.choices, 'selection')
        require(all(isinstance(t, Target) and type(t.number) is int
                    and (t.group is None or type(t.group) is str) for t in self.targets)
                and all(type(label) is str and 0 < len(label.strip()) <= 128 for label in self.choices), 'selection')
        require(len({t.target_id for t in self.targets}) == len(self.targets)
                and all(isinstance(t.target_id, str) and t.target_id for t in self.targets), 'duplicate_id')
        require(self.root.is_absolute() and self.root.resolve(strict=True) == self.root, 'root')
        fs.locate(self.root, roots=[self.root], discover=True)

    def labels(self, export):
        """Validate the whole batch before returning labels. Omitted IDs undo old choices."""
        require(type(export) is dict and set(export) == {'version', 'decisions'}
                and type(export['version']) is int and export['version'] == 1, 'export')
        rows = export['decisions']
        require(type(rows) is list and len(rows) <= len(self.targets), 'decisions')
        selected = {t.target_id: t for t in self.targets}
        labels = {}
        for row in rows:
            require(type(row) is dict and set(row) == {'target_id', 'sha256', 'number', 'proposed', 'decision'},
                    'decision_fields')
            sid, label = row['target_id'], row['decision']
            require(type(sid) is str and sid in selected and sid not in labels, 'target')
            target = selected[sid]
            require(type(row['number']) is int and row['number'] == target.number
                    and row['sha256'] == target.sha256, 'stale')
            require(type(label) is str and label in self.choices, 'label')
            labels[sid] = label
        for target in self.targets:
            require(digest(_checked(self.root, target.path)) == target.sha256, 'changed')
        return labels

    def choose(self, export, sid, label, *, group=False):
        """Return a new export. Use None to undo one target or its explicit group."""
        current = self.labels(export)
        selected = {t.target_id: t for t in self.targets}
        require(sid in selected and (not group or selected[sid].group), 'target')
        require(label is None or type(label) is str and label in self.choices, 'label')
        for target in self.targets:
            if target.target_id == sid or group and target.group == selected[sid].group:
                if label is None:
                    current.pop(target.target_id, None)
                else:
                    current[target.target_id] = label
        return dict(version=1, decisions=[
            dict(target_id=t.target_id, sha256=t.sha256, number=t.number,
                 proposed=None, decision=current[t.target_id])
            for t in self.targets if t.target_id in current])
