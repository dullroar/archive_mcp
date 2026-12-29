"""MCP-06, MCP-07. Relink a local catalog without moving any files."""
from html import escape
from urllib.parse import quote
from intake import component, digest, locate, require


def relink(root, occurrences, verified):
    """Keep all memberships. Verify each distinct target once per snapshot."""
    updated, targets, seen = [], {}, set()
    for row in occurrences:
        require(row['id'] not in seen, 'duplicate_occurrence')
        seen.add(row['id'])
        target = verified[row['primary_id']]
        path = target['path']
        if path not in targets:
            targets[path] = digest(locate(root, path))
        require(row['sha256'] == target['sha256'] == targets[path], 'stale_reference')
        history = list(row.get('history', []))
        if path != row['path']:
            history.append(row['path'])
        updated.append(dict(row, history=history, path=path))
    return updated


def views(occurrences, targets, active):
    """Keep every occurrence in history. Only live targets receive links."""
    active = set(active)
    require(active <= targets.keys(), 'unknown_active')
    history, live, seen = [], [], set()
    for row in occurrences:
        sid = row['primary_id']
        require(sid in targets and row['id'] not in seen, 'invalid_reference')
        seen.add(row['id'])
        target = targets[sid]
        require(row['sha256'] == target['sha256'], 'stale_reference')
        history.append(dict(row))
        if sid in active:
            live.append(dict(row, path=target['path']))
    return dict(live=live, history=history)


def browser(rows):
    """Search only published, escaped IDs and current names. No network resources."""
    page = ['''<!doctype html><html lang="en"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'">
<title>Offline catalog</title><h1>Offline catalog</h1>
<label>Search by name or occurrence <input type="search" id="query"></label>
<output id="count" aria-live="polite"></output><ul>''']
    for row in rows:
        path = row['path']
        for part in path.split('/'):
            component(part)
        page.append(f'<li><a href="{quote(path)}">{escape(str(row["id"]))} · {escape(path)}</a></li>')
    page.append('''</ul><script>
const query = document.querySelector("#query");
function filter() {
  const term = query.value.toLowerCase();
  let n = 0;
  for (const li of document.querySelectorAll("li")) {
    li.hidden = !li.textContent.toLowerCase().includes(term);
    if (!li.hidden) n++;
  }
  document.querySelector("#count").textContent = n + " occurrences";
}
query.addEventListener("input", filter);
filter();
</script></html>''')
    return '\n'.join(page)


def publish(root, occurrences, targets, active, name='catalog.html'):
    """Verify every live reference before atomic no-replace publication."""
    import os
    import tempfile
    from pathlib import Path
    import mcp_fs_policy as fs

    output = root / component(name)
    fs.locate(output, roots=[root], output=True)
    data = views(occurrences, targets, active)
    for item in data['live']:
        fs.check(root / item['path'], discover=True)
    live = relink(root, data['live'], targets)
    html = browser(live)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        staged = Path(tmp) / 'index.html'
        with staged.open('x', encoding='utf-8') as stream:
            stream.write(html)
            stream.flush()
            os.fsync(stream.fileno())
        fs.publish(staged, output)
    return data
