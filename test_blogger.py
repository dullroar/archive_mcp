"""Synthetic Blogger pages. Each recommendation is specific to one occurrence."""
import hashlib
from unittest.mock import patch

import blogger
import intake
from test_inventory import Scratch


def article(name='a', text='A &amp; B', image='one.jpg', link=True):
    title = f'<a href="https://example.org/{name}">{name}</a>' if link else name
    return (f'<div class="post hentry"><h3 class="post-title entry-title">{title}</h3>'
            f'<div class="post-body entry-content"><p>{text}</p><img src="{image}">'
            '<script>throw 1</script><style>.post {display:none}</style></div>'
            '<abbr class="published" title="2007-07-01">Sunday</abbr></div>')


def anchor(row):
    return dict(id='decision', **{key: row[key] for key in ('permalink', 'body_fingerprint', 'media_fingerprint')})


class Blogger(Scratch):
    def index(self, html, path='month.html'):
        data = html.encode()
        page = self.src / path
        page.write_bytes(data)
        with patch('socket.socket.connect', side_effect=AssertionError('network')):
            result = blogger.index_page(self.item(path))
        self.assertEqual(page.read_bytes(), data)
        self.assertEqual(result['page'], {'id': path, 'sha256': hashlib.sha256(data).hexdigest()})
        return result

    def test_reorder_and_repeated_post_edits(self):
        first, other = article(), article('b', 'Second')
        a, b = self.index(first + other)['rows']
        self.assertEqual((a['ordinal'], a['title'], a['published']), (1, 'a', '2007-07-01'))
        self.assertEqual(a['warnings'], [])
        self.assertEqual(a['media'], [{'tag': 'img', 'src': 'one.jpg'}])
        self.assertEqual(a['body_fingerprint'], 'text-v1:' + hashlib.sha256(b'A & B').hexdigest())
        self.assertNotEqual(a['article_id'], b['article_id'])
        baseline = [anchor(a)]
        month = self.index(other + first)
        home = self.index(first, 'home.html')
        for index in [month, home]:
            copy = index['rows'][-1]
            self.assertEqual(copy['article_id'], a['article_id'])
            self.assertNotEqual(copy['occurrence_id'], a['occurrence_id'])
            self.assertEqual(blogger.reconcile(baseline, index['rows']), [
                dict(id='decision', status='match', flags=[], occurrence_id=copy['occurrence_id'])])
        self.assertEqual(month['rows'][0]['article_id'], b['article_id'])
        for text, image, flags in [('Edit', 'one.jpg', ['changed_text']),
                                   ('A &amp; B', 'two.jpg', ['changed_media']),
                                   ('Edit', 'two.jpg', ['changed_text', 'changed_media'])]:
            edited = self.index(article(text=text, image=image), 'home.html')
            result, = blogger.reconcile(baseline, edited['rows'])
            self.assertEqual((result['status'], result['flags']), ('review', flags))
        self.assertEqual((self.src / 'month.html').read_text(), other + first)

    def test_unresolved_missing_and_ambiguous(self):
        a = self.index(article())['rows'][0]
        no_link = self.index(article(link=False))['rows'][0]
        self.assertIsNone(no_link['article_id'])
        self.assertIn('missing_permalink', no_link['warnings'])
        self.assertEqual(blogger.reconcile([anchor(no_link)], [a])[0]['status'], 'review')
        for html, flag in [(article(link=False), 'missing_content'), (article('b'), 'missing_content'),
                           (article() * 2, 'ambiguous_identity'), ('<p>empty</p>', 'missing_content'),
                           (article().split('<div class="post-body')[0] + '</div>', 'missing_content'),
                           (article()[:-6], 'incomplete_post')]:
            result, = blogger.reconcile([anchor(a)], self.index(html)['rows'])
            self.assertEqual(result['status'], 'review')
            self.assertIn(flag, result['flags'])

    def test_bookmark_and_inert_content(self):
        html = ('<article><h2 class="entry-title">A</h2><time datetime="2007-07-01"></time>'
                '<div itemprop="articleBody">A  &amp; <b>B</b><img src="one.jpg">'
                '<a rel="bookmark" href="https://example.org/b"> </a></div>'
                '<a rel="bookmark" href="https://example.org/a"></a></article>')
        a = self.index(article())['rows'][0]
        current = self.index(html)['rows']
        self.assertEqual(blogger.reconcile([anchor(a)], current)[0]['status'], 'match')
        self.assertEqual(current[0]['published'], '2007-07-01')
        self.assertIsNone(self.index(article().replace('https://example.org/a', 'javascript:bad'))['rows'][0]['permalink'])

    def test_conflicting_evidence_and_linked_media(self):
        hidden = '<template>' + article() + '</template>'
        linked = article().replace('<img src="one.jpg">', '<a href="big.jpg"><img src="one.jpg"></a>')
        row, = self.index(hidden + linked)['rows']
        self.assertEqual(row['media'][0]['href'], 'big.jpg')
        swapped = self.index(linked.replace('big.jpg', 'new.jpg'))['rows']
        self.assertEqual(blogger.reconcile([anchor(row)], swapped)[0]['flags'], ['changed_media'])
        conflict = article().replace('<abbr', '<a rel="bookmark" href="https://example.org/b"></a><abbr')
        for html in [conflict, conflict + linked]:
            result, = blogger.reconcile([anchor(row)], self.index(html)['rows'])
            self.assertEqual(result['flags'], ['ambiguous_identity'])

    def test_bounds_and_policy(self):
        with patch.object(blogger, 'MAX_HTML', 20), self.assertRaisesRegex(intake.Rejected, 'page_limit'):
            self.index(article())
        with self.assertRaisesRegex(intake.Rejected, 'unsafe_path'):
            blogger.index_page(self.item('../page.html'))
        with self.assertRaisesRegex(intake.fs.Denied, 'hidden'):
            self.index(article(), '.month.html')
