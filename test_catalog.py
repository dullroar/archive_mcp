from html.parser import HTMLParser
from urllib.parse import unquote

from catalog import browser, relink
from intake import digest, locate, Rejected
from test_inventory import Scratch


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.links.append(unquote(dict(attrs)['href']))


class Memberships(Scratch):
    def test_mcp_06_07_every_offline_link(self):
        targets, rows = {}, []
        for i in range(1113):
            path = self.dest / f'new #{i}.txt'
            path.write_text(str(i))
            sha = digest(path)
            targets[i] = dict(path=path.name, sha256=sha)
            rows.append(dict(id=f'first-{i}', primary_id=i, path=f'prior/{i}', sha256=sha))
            if i < 57:
                rows.append(dict(rows[-1], id=f'other-{i}', path=f'other/{i}'))
        updated = relink(self.dest, rows, targets)
        parser = Links()
        parser.feed(browser(updated))
        self.assertEqual(len(parser.links), 1170)
        self.assertEqual(len(set(parser.links)), 1113)
        for old, link, row in zip(rows, parser.links, updated, strict=True):
            self.assertEqual(row['history'], [old['path']])
            self.assertEqual(digest(locate(self.dest, link)), old['sha256'])
        (self.dest / targets[0]['path']).write_text('changed')
        with self.assertRaisesRegex(Rejected, 'stale_reference'):
            relink(self.dest, rows, targets)
