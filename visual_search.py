"""MCP-23. Local vector adapter. Precomputed embeddings and CPU cosine ranking."""
import base64
from collections import defaultdict
import html
import json
import math
import platform

from intake import digest, identity, locate, require


def providers():
    try:
        import onnxruntime
        available = onnxruntime.get_available_providers()
    except (ImportError, OSError):
        available = []
    return {'used': 'python-cpu', 'version': platform.python_version(), 'onnx_available': available}


def normalized(values, width):
    require(0 < width <= 4096 and len(values) == width and all(math.isfinite(x) for x in values), 'shape')
    norm = math.hypot(*values)
    require(math.isfinite(norm) and norm > 0, 'zero_vector')
    return tuple(x / norm for x in values)


def rank(vector, pool):
    # Stable ordering within the declared 1e-8 score resolution.
    scores = [(key, round(math.fsum(x*y for x, y in zip(vector, other, strict=True)), 8))
              for key, other in pool.items()]
    return sorted(scores, key=lambda item: (-item[1], item[0]))


class Search:
    """Local evidence only. A similarity score never grants file operations."""

    def __init__(self, settings, vocabulary):
        require(settings['version'] == 1 and settings['metric'] == 'cosine'
                and settings['normalization'] == 'l2', 'unsupported_contract')
        require(all(settings.get(k) for k in ('model_revision', 'tokenizer_revision', 'preprocessing',
                                             'prompts', 'vocabulary_revision')), 'missing_pin')
        self.width = settings['width']
        self.threshold = settings['threshold']
        self.margin = settings['margin']
        require(2 <= len(vocabulary) <= 512 and 0 <= self.margin <= 2 and -1 <= self.threshold <= 1,
                'settings')
        self.labels = {k: normalized(v, self.width) for k, v in vocabulary.items()}
        self.run = {'settings': settings, 'provider': providers(), 'vocabulary_hash': identity(vocabulary)}
        require(len(settings['model_sha256']) == 64, 'model_pin')
        self.rows, self.vectors = {}, {}
        self.members = defaultdict(list)

    def add(self, row, embedding):
        sid, sha = row['id'], row['source_sha256']
        require(len(self.rows) < 10000 and sid not in self.rows, 'duplicate_or_limit')
        require(embedding['source_sha256'] == sha and embedding['preview_sha256'] == row['sha256']
                and embedding['model_sha256'] == self.run['settings']['model_sha256'], 'stale_embedding')
        vector = normalized(embedding['values'], self.width)
        scores = rank(vector, self.labels)
        margin = scores[0][1] - scores[1][1]
        abstain = scores[0][1] < self.threshold or margin < self.margin or bool(row['warnings'])
        decision = {'id': sid, 'sha256': sha, 'warnings': list(row['warnings']),
                    'lead': None if abstain else scores[0][0], 'alternates': scores[:3], 'margin': margin,
                    'cache_key': identity([embedding, self.run, row['warnings']])}
        self.members[sha].append(sid)
        self.rows[sid] = decision
        self.vectors[sid] = vector
        return decision

    def nearest(self, sid, limit=10):
        require(0 < limit <= 100, 'limit')
        candidates = {k: v for k, v in self.vectors.items() if k != sid}
        return [{'score': score, 'same_bytes': self.rows[k]['sha256'] == self.rows[sid]['sha256'],
                 **self.rows[k]} for k, score in rank(self.vectors[sid], candidates)[:limit]]


async def histogram_embedding(host, row):
    """Bounded fallback for exposure similarity only. No semantic inference."""
    path = locate(host.roots['job'], row['output'])
    require(digest(path) == row['sha256'], 'changed')
    data = await host.call('vips', 'image_histogram', input_path=row['output'], bins=16)
    require(len(data['counts']) == 16 and digest(path) == row['sha256'], 'changed')
    return dict(source_sha256=row['source_sha256'], preview_sha256=row['sha256'],
                model_sha256=identity('vips-luma-16-v1'), values=data['counts'])


def review_page(root, pairs):
    """Build a self-contained, private HTML review. Only embed checked previews."""
    require(len(pairs) <= 32, 'page_limit')
    cards = []
    for pair in pairs:
        require(len(pair) == 2, 'pair')
        for row, preview in pair:
            path = locate(root, preview['output'])
            require(row['id'] == preview['id'] and row['sha256'] == preview['source_sha256']
                    and path.stat().st_size <= 256 * 1024 and digest(path) == preview['sha256'], 'stale')
            data = path.read_bytes()
            require(data.startswith(b'\x89PNG\r\n\x1a\n'), 'preview_type')
            url = base64.b64encode(data).decode('ascii')
            facts = html.escape(json.dumps(row, ensure_ascii=False))
            cards.append(f'<article><img alt="Local preview" src="data:image/png;base64,{url}">'
                         f'<strong>{html.escape(", ".join(row["warnings"]))}</strong>'
                         f'<pre>{facts}</pre><label>Review decision <input maxlength="256"></label></article>')
    return """<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<title>Private image review</title>
<style>body{font:16px system-ui;max-width:68rem;margin:auto}main{display:grid;grid-template-columns:1fr 1fr;gap:1rem}
article{border:1px solid #999;padding:1rem;min-width:0}pre{white-space:pre-wrap;overflow-wrap:anywhere}
strong{color:#a21;display:block}button{padding:.6rem}</style>
<h1>Private image review</h1><p>Labels are search leads. Review each source separately.</p>
<button id="save">Export decisions</button><main>""" + ''.join(cards) + """</main>
<script>document.getElementById('save').onclick=()=>{
const rows=Array.from(document.querySelectorAll('article'),a=>({
 ...JSON.parse(a.querySelector('pre').textContent),decision:a.querySelector('input').value}))
const link=document.createElement('a')
link.href=URL.createObjectURL(new Blob([JSON.stringify({version:1,rows})],{type:'application/json'}))
link.download='decisions.json'
link.click()
setTimeout(()=>URL.revokeObjectURL(link.href),1000)
}</script>"""
