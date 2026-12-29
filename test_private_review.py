"""Synthetic private review evidence with no external models or user files."""
import json
from types import SimpleNamespace
from unittest.mock import patch

from fixture import tile
from intake import digest, identity, Rejected
from private_review import correct, corrections, review_queue, ocr
from test_inventory import Scratch


class PrivateReview(Scratch):
    def test_conflicting_named_dog_backlit_pair_and_abstention(self):
        sources = {
            'other': dict(name='unrelated.jpg', filename_hint='named dog'),
            'pet': dict(name='pet.heic', local_time='2020-12-01T10:30:00'),
            'backlit': dict(name='backlit.jpeg', local_time='2020-12-01T10:30:00'),
            'sign': dict(name='distant.png'),
        }
        predictions = {}
        for sid, item in sources.items():
            item['sha256'] = identity(sid)
            predictions[sid] = dict(id=sid, sha256=item['sha256'], lead=None if sid == 'sign' else 'animal')
        queue = review_queue(predictions, sources)
        self.assertEqual(queue['other']['reasons'], ['filename_conflict'])
        for i in ('pet', 'backlit'):
            self.assertEqual(queue[i]['reasons'], ['same_time_pair'])
        self.assertTrue(all(row['lead'] is None for row in queue.values()))
        db = self.dest / 'reviews.db'
        revision = queue['other']['revision']
        with self.assertRaisesRegex(Rejected, 'review_required'):
            correct(db, queue, 'other', 'unrelated', revision=revision)
        correct(db, queue, 'other', 'unrelated', revision=revision, acknowledge=['filename_conflict'])
        correct(db, queue, 'sign', None, revision=queue['sign']['revision'])
        self.assertEqual(corrections(db, queue), {'other': 'unrelated', 'sign': None})
        queue['other']['sha256'] = identity('changed')
        self.assertEqual(corrections(db, queue), {'sign': None})

    def test_no_ocr_payload_in_results(self):
        binary, data, preview = self.src / 'engine', self.src / 'eng.traineddata', self.src / 'page.png'
        binary.write_bytes(b'engine')
        data.write_bytes(b'data')
        tile(preview)
        row = dict(id='document', output=preview.name, source_sha256=identity('document'), sha256=digest(preview))
        for words in (['private', 'text', 'invoice', 'total'], ['sign']):
            response = 'header\n' + ''.join('5' + '\t0'*9 + '\t98\t' + w + '\n' for w in words)
            with patch('private_review.subprocess.run', return_value=SimpleNamespace(
                    returncode=0, stdout=response.encode())):
                value = ocr(self.src, row, binary=binary, binary_sha256=digest(binary),
                            traineddata=data, data_sha256=digest(data))
            self.assertEqual(value['status'], 'review' if len(words) > 1 else 'abstain')
            self.assertNotIn('private', json.dumps(value))
            self.assertEqual(digest(preview), row['sha256'])
