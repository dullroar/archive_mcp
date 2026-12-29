"""MCP-32. Optional local inference on bounded, verified PNG derivatives only."""
import hashlib
import io
import json
import re
import sqlite3
import struct
import subprocess
from contextlib import closing
from pathlib import Path

import mcp_fs_policy as fs
from intake import digest, identity, locate, require, Rejected
from visual_search import normalized


def _read_preview(root, row):
    fs.locate(row['output'], roots=[root], discover=True)
    path = locate(root, row['output'])
    require(path.stat().st_size <= 8 * 1024**2, 'preview_limit')
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == row['sha256'], 'stale_preview')
    require(data.startswith(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR') and len(data) >= 24,
            'preview_format')
    width, height = struct.unpack('>II', data[16:24])
    require(0 < width <= 4096 and 0 < height <= 4096 and width * height <= 8_000_000, 'preview_limit')
    return data


class Encoder:
    """Pinned CLIP-style image encoder. Use only owner-provisioned single-file models."""
    def __init__(self, model, settings, provider='CPUExecutionProvider'):
        import onnxruntime as ort
        import numpy as np
        import PIL
        require(ort.__version__ == '1.23.2' and np.__version__ == '2.3.5'
                and PIL.__version__ == '12.1.1', 'runtime_pin')
        require(settings['preprocessing'] == 'clip-rgb-center-224-v1'
                and 0 < settings['width'] <= 4096 and settings['model_revision'], 'model_contract')
        fs.locate(model)
        require(model.is_file() and model.stat().st_size <= 1024**3, 'model_limit')
        data = model.read_bytes()
        require(hashlib.sha256(data).hexdigest() == settings['model_sha256'], 'model_pin')
        require(provider in ort.get_available_providers(), 'provider_unavailable')
        opt = ort.SessionOptions()
        opt.log_severity_level = 4
        opt.intra_op_num_threads = 1
        if provider != 'CPUExecutionProvider':
            opt.add_session_config_entry('session.disable_cpu_ep_fallback', '1')
        self.session = ort.InferenceSession(data, sess_options=opt, providers=[provider])
        self.session.disable_fallback()
        inputs, outputs = self.session.get_inputs(), self.session.get_outputs()
        require(self.session.get_providers()[0] == provider and len(inputs) == len(outputs) == 1
                and inputs[0].type == 'tensor(float)' and inputs[0].shape[1:] == [3, 224, 224]
                and outputs[0].shape[1:] == [settings['width']], 'model_shape')
        self.input = inputs[0].name
        self.pin = dict(model_sha256=settings['model_sha256'], revision=settings['model_revision'],
                        preprocessing=settings['preprocessing'], runtime=ort.__version__, provider=provider)
        self.width = settings['width']

    def encode(self, root, row):
        from PIL import Image, ImageOps
        import numpy as np
        data = _read_preview(root, row)
        with Image.open(io.BytesIO(data), formats=['PNG']) as source:
            require(source.n_frames == 1, 'preview_format')
            image = ImageOps.fit(source.convert('RGB'), (224, 224), method=Image.Resampling.BICUBIC)
            pixels = np.asarray(image, dtype=np.float32) / 255
        pixels = (pixels - [0.48145466, 0.4578275, 0.40821073]) / [0.26862954, 0.26130258, 0.27577711]
        batch = pixels.transpose(2, 0, 1)[None].astype('float32')
        vector, = self.session.run(None, {self.input: batch})
        require(vector.shape == (1, self.width), 'model_shape')
        return dict(self.pin, source_sha256=row['source_sha256'], preview_sha256=row['sha256'],
                    values=list(normalized(vector[0].tolist(), self.width)))


def ocr(root, row, *, binary, binary_sha256, traineddata, data_sha256):
    """Use a locally pinned Tesseract executable and language. Export evidence codes only."""
    for path, expected in ((binary, binary_sha256), (traineddata, data_sha256)):
        require(path.is_absolute() and path.is_file() and digest(path) == expected, 'engine_pin')
    language = traineddata.stem
    require(traineddata.suffix == '.traineddata' and re.fullmatch('[a-zA-Z_0-9]+', language), 'language')
    data = _read_preview(root, row)
    try:
        result = subprocess.run([str(binary), 'stdin', 'stdout', '--tessdata-dir', str(traineddata.parent),
                                 '-l', language, '--psm', '6', 'tsv'], input=data, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        raise Rejected('ocr_unavailable') from None
    require(not result.returncode and len(result.stdout) <= 4 * 1024**2, 'ocr_failure')
    words = []
    for line in result.stdout.decode('utf-8', errors='replace').splitlines()[1:]:
        fields = line.split('\t', 11)
        if len(fields) == 12 and fields[0] == '5':
            try:
                confidence = float(fields[10])
            except ValueError:
                continue
            if confidence >= 60 and fields[11].strip():
                words.append(fields[11].casefold())
    cues = []
    if len(words) >= 4:
        cues.append('multiple_words')
    if len(set(words) & {'invoice', 'amount', 'receipt', 'subtotal', 'total', 'payment'}) >= 2:
        cues.append('financial_terms')
    return dict(id=row['id'], source_sha256=row['source_sha256'], preview_sha256=row['sha256'],
                engine='tesseract', binary_sha256=binary_sha256, data_sha256=data_sha256,
                language=language, cues=cues, status='review' if cues else 'abstain')


def review_queue(predictions, sources):
    """Join independent filename hints and exact local capture stamps before manual decisions."""
    require(len(sources) <= 10000 and set(sources) == set(predictions), 'review_ids')
    pairs = {}
    for sid, item in sources.items():
        require(item['sha256'] == predictions[sid]['sha256'] and predictions[sid]['id'] == sid, 'stale')
        stamp = item.get('local_time')
        fmt = Path(item['name']).suffix.lower()
        if stamp and 'T' in stamp and fmt in ('.heic', '.jpg', '.jpeg'):
            pairs.setdefault(stamp, {}).setdefault('heic' if fmt == '.heic' else 'jpeg', []).append(sid)
    result = {}
    for sid, item in sources.items():
        lead = predictions[sid]['lead']
        reasons = []
        if item.get('filename_hint') and item['filename_hint'] != lead:
            reasons.append('filename_conflict')
        siblings = pairs.get(item.get('local_time'), {})
        if len(siblings) == 2 and any(sid in ids for ids in siblings.values()):
            reasons.append('same_time_pair')
        if predictions[sid].get('warnings'):
            reasons.append('preview_warning')
        result[sid] = dict(id=sid, sha256=item['sha256'], reasons=reasons,
                           lead=None if reasons else lead, revision=identity([item, predictions[sid], siblings]))
    return result


def correct(db, queue, sid, label, *, revision, acknowledge=()):
    """Record one human override or abstention. Never publish an automatic label."""
    item = queue[sid]
    require(revision == item['revision'] and set(acknowledge) == set(item['reasons']), 'review_required')
    require(label is None or isinstance(label, str) and 0 < len(label.strip()) <= 128, 'label')
    fs.locate(db, output=True)
    with closing(sqlite3.connect(db)) as con, con:
        con.execute('''CREATE TABLE IF NOT EXISTS corrections(
            seq INTEGER PRIMARY KEY, occurrence TEXT, sha TEXT, revision TEXT, label TEXT, flags TEXT)''')
        con.execute('INSERT INTO corrections(occurrence,sha,revision,label,flags) VALUES(?,?,?,?,?)',
                    (sid, item['sha256'], revision, label, json.dumps(item['reasons'])))


def corrections(db, queue):
    """Return the last manual choice for each exact occurrence, digest and revision."""
    fs.locate(db)
    if not db.exists():
        return {}
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as con:
        return {i: label for i, sha, rev, label in con.execute(
            'SELECT occurrence,sha,revision,label FROM corrections ORDER BY seq')
            if i in queue and (sha, rev) == (queue[i]['sha256'], queue[i]['revision'])}
