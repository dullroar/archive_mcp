"""MCP-06, MCP-07. Relink a local catalog without moving any files."""
from html import escape
from urllib.parse import quote
from intake import digest, locate, require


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


def browser(rows):
    links = ['<!doctype html><meta charset="utf-8"><title>Offline catalog</title><ul>']
    for row in rows:
        links.append(f'<li><a href="{quote(row["path"])}">{escape(row["id"])}</a></li>')
    return '\n'.join(links + ['</ul>'])
