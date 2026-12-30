"""Read-only evidence for individual articles on local Blogger pages."""
import hashlib
import unicodedata
from collections import Counter
from html.parser import HTMLParser
from urllib.parse import urlsplit

import intake

MAX_HTML = 8 * 1024**2
MAX_POSTS = 500
VOID = set('area base br col embed hr img input link meta param source track wbr'.split())
BLOCK = set('br div p li ul ol blockquote pre hr tr td h1 h2 h3 h4 h5 h6'.split())
MEDIA = {'img', 'video', 'audio', 'source', 'iframe', 'embed', 'object', 'track'}
INERT = {'script', 'style', 'template', 'noscript'}


def normalized(parts):
    return unicodedata.normalize('NFC', ' '.join(''.join(parts).split()))


def permalink(value):
    """Accept only unambiguous absolute web links. Never resolve or visit them."""
    try:
        parsed = urlsplit(value)
        if (len(value) <= 2048 and parsed.scheme in ('https', 'http') and parsed.hostname and not parsed.username
                and not parsed.fragment and not any(c.isspace() for c in value)):
            return value
    except ValueError:
        pass
    return None


class Posts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.stack = []
        self.ignored = []

    def handle_starttag(self, tag, attrs):
        if tag in INERT:
            intake.require(len(self.ignored) < 256, 'html_depth')
            self.ignored.append(tag)
        if self.ignored:
            return
        attr = {k: v or '' for k, v in attrs}
        classes = set(attr.get('class', '').split())
        prop = attr.get('itemprop')
        post = tag == 'article' or 'post' in classes or 'hentry' in classes
        if not self.stack:
            if not post or tag in VOID:
                return
            intake.require(len(self.rows) < MAX_POSTS, 'post_limit')
            self.title, self.body, self.date, self.media = [], [], [], []
            self.links, self.warnings = set(), set()
            self.bodies = 0
            self.stack.append((tag, 'post', None))
            return

        _, scope, href = self.stack[-1]
        if scope == 'body':
            if tag == 'a':
                href = attr.get('href')
            if tag in BLOCK:
                self.body.append(' ')
            if tag in MEDIA:
                refs = {k: attr[k] for k in ('src', 'srcset', 'data-src', 'data-srcset', 'poster', 'data')
                        if attr.get(k)}
                if refs:
                    if href:
                        refs['href'] = href
                    self.media.append({'tag': tag, **refs})
                elif tag not in ('video', 'audio'):
                    self.warnings.add('missing_media')
        else:
            if classes & {'post-body', 'entry-content'} or prop == 'articleBody':
                scope = 'body'
                self.bodies += 1
            elif classes & {'post-title', 'entry-title'} or prop == 'headline':
                scope = 'title'
            elif tag == 'time' or 'published' in classes or prop == 'datePublished':
                value = attr.get('datetime') or attr.get('content') or attr.get('title')
                if not self.date:
                    if value:
                        self.date.append(value)
                    else:
                        scope = 'date'
            if tag in ('a', 'link') and (scope == 'title' or 'timestamp-link' in classes
                    or 'bookmark' in attr.get('rel', '').split() or prop == 'url'):
                link = permalink(attr.get('href', '').strip())
                if link:
                    self.links.add(link)
        if tag not in VOID:
            intake.require(len(self.stack) < 256, 'html_depth')
            self.stack.append((tag, scope, href))

    def handle_data(self, data):
        if not self.ignored and self.stack and self.stack[-1][1] in ('title', 'body', 'date'):
            getattr(self, self.stack[-1][1]).append(data)

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored[-1]:
                self.ignored.pop()
            return
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                if self.stack[i][1] == 'body' and tag in BLOCK:
                    self.body.append(' ')
                del self.stack[i:]
                if not self.stack:
                    self.finish()
                break

    def finish(self):
        title, date, body = map(normalized, (self.title, self.date, self.body))
        link = next(iter(self.links)) if len(self.links) == 1 else None
        if not link:
            self.warnings.add('ambiguous_identity' if self.links else 'missing_permalink')
        if not title:
            self.warnings.add('missing_title')
        if not date:
            self.warnings.add('missing_date')
        if not self.bodies or not (body or self.media):
            self.warnings.add('missing_content')
        if self.bodies > 1:
            self.warnings.add('ambiguous_identity')
        self.rows.append(dict(ordinal=len(self.rows) + 1, permalink=link, title=title or None,
                              published=date or None, article_id=intake.identity(link) if link else None,
                              body_fingerprint='text-v1:' + hashlib.sha256(body.encode()).hexdigest(),
                              media_fingerprint='media-v1:' + intake.identity(self.media),
                              media=self.media, warnings=sorted(self.warnings)))
        if len(self.links) > 1:
            self.rows[-1]['conflicting_permalinks'] = sorted(self.links)


def index_page(item):
    path = intake.relative_source(item)
    before = intake.revision(path)
    intake.require(path.is_file() and before[2] <= MAX_HTML, 'page_limit')
    with path.open('rb') as stream:
        data = stream.read(MAX_HTML + 1)
    intake.require(len(data) == before[2] and intake.revision(path) == before, 'changed')
    parser = Posts()
    try:
        parser.feed(data.decode('utf-8-sig'))
        parser.close()
    except (UnicodeDecodeError, AssertionError) as exc:
        raise intake.Rejected('invalid_html') from exc
    if parser.stack:
        parser.warnings.add('incomplete_post')
        parser.finish()
    page = {'id': item['id'], 'sha256': hashlib.sha256(data).hexdigest()}
    counts = Counter(r['permalink'] for r in parser.rows)
    for row in parser.rows:
        counts.update(row.get('conflicting_permalinks', []))
    for row in parser.rows:
        row['occurrence_id'] = intake.identity([page, row['ordinal']])
        if row['permalink'] and counts[row['permalink']] > 1 and 'ambiguous_identity' not in row['warnings']:
            row['warnings'].append('ambiguous_identity')
    return {'page': page, 'rows': parser.rows, 'warnings': [] if parser.rows else ['missing_content']}


def reconcile(anchors, rows):
    """Compare selected anchors to a complete single-page index. Return evidence only."""
    intake.require(len({a['id'] for a in anchors}) == len(anchors), 'duplicate_id')
    results = []
    for anchor in anchors:
        link = anchor['permalink']
        matches = [r for r in rows if link and (r['permalink'] == link
                   or link in r.get('conflicting_permalinks', []))]
        result = {'id': anchor['id']}
        if not link or len(matches) > 1 or (matches and 'ambiguous_identity' in matches[0]['warnings']):
            flags = ['ambiguous_identity']
        elif not matches:
            flags = ['missing_content']
        else:
            row = matches[0]
            result['occurrence_id'] = row['occurrence_id']
            flags = [w for w in row['warnings'] if w in ('missing_content', 'incomplete_post', 'missing_media')]
            if row['body_fingerprint'] != anchor['body_fingerprint']:
                flags.append('changed_text')
            if row['media_fingerprint'] != anchor['media_fingerprint']:
                flags.append('changed_media')
        results.append({**result, 'status': 'review' if flags else 'match', 'flags': flags})
    return results
