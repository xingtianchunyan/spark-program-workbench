import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import source_archive as arc, source_links as links


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'collection'
        self.store = arc.Archive(self.path)
        self.url = 'https://talk.nervos.org/t/9700.json'
        self.get = self.enterContext(patch.object(arc, 'download', return_value=b'{"id":9700}'))

    def test_single_immutable_observation_and_revision_batches(self):
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(self.store.fetch, [self.url]*5)), [{'id':9700}]*5)
        self.get.assert_called_once()
        new = arc.Archive(self.path.parent/'next')
        self.get.return_value = b'{"id":9700,"version":2}'
        self.assertEqual(new.fetch(self.url)['version'], 2)
        self.assertNotEqual(new.manifest()[0]['sha256'], self.store.manifest()[0]['sha256'])
        replay = arc.Archive(self.path, offline=True)
        self.assertEqual(replay.fetch(self.url), {'id': 9700})
        with self.assertRaises(ValueError):
            replay.fetch('https://talk.nervos.org/t/10100.json')
        self.assertEqual(self.get.call_count, 2)

    def test_failure_then_resume_and_tamper(self):
        self.get.side_effect = [ValueError('HTTP 429'), b'{"id":9700}']
        with self.assertRaisesRegex(ValueError, '429'):
            self.store.fetch(self.url)
        with self.assertRaisesRegex(ValueError, '429'):
            arc.Archive(self.path, offline=True).fetch(self.url)
        self.store.fetch(self.url)
        self.assertTrue(self.store.failures()[0]['recovered'])
        next(self.path.glob('*.raw')).write_bytes(b'{"id":9701}')
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            self.store.manifest()

    def test_malformed_response_and_swapped_source(self):
        self.get.side_effect = [b'<html>', b'{"id":9700}']
        with self.assertRaises(ValueError):
            self.store.fetch(self.url)
        self.assertEqual(self.store.manifest(), [])
        self.store.fetch(self.url)
        index = next(self.path.glob('*.json'))
        meta = json.loads(index.read_bytes())
        meta['url'] += '?misdirected=1'
        index.write_text(json.dumps(meta))
        with self.assertRaisesRegex(ValueError, 'provenance'):
            self.store.fetch(self.url)

    def test_no_arbitrary_fetch_or_overwrite(self):
        for url in ['http://localhost:8765/', 'https://talk.nervos.org@localhost/t/1.json',
                    'https://talk.nervos.org/admin.json', 'file:///data', 'https://github.com/a/b/../../c']:
            with self.assertRaises(ValueError):
                self.store.fetch(url)
        self.get.assert_not_called()
        with self.assertRaises(ValueError):
            arc.private_path(arc.ROOT/'report')
        with self.assertRaises(ValueError):
            arc.private_path('/data/state')
        arc.exclusive(self.path/'out', b'1')
        with self.assertRaises(FileExistsError):
            arc.exclusive(self.path/'out', b'2')
        self.assertEqual((self.path/'out').read_bytes(), b'1')

    def test_no_login_no_redirect_no_automatic_document_claim(self):
        def ref(link):
            return dict(kind='link', value=link, url=self.url)
        rows = [ref('https://github.com/owner/repo?token=ignore'), ref('https://localhost/a'),
                ref('https://docs.google.com/document/d/aaaaaaaaaaaaa/edit'),
                ref('https://discord.com/channels/a/b'),ref('https://www.notion.so/'+'a'*32)]
        self.get.return_value = b'<html>Service login</html>'
        result = links.collect(self.store, rows)
        self.assertEqual(result['counts'], {'reference_only':4,'unconfirmed_content':1})
        self.assertNotIn('google', str(self.get.call_args_list))
        self.assertNotIn('notion', str(self.get.call_args_list))
        self.assertNotIn('token', str(self.get.call_args_list))
        self.assertNotIn('localhost', str(self.get.call_args_list))
        self.assertEqual(links.collect(self.store, rows, limit=0)['counts']['deferred_limit'],1)
        self.assertEqual(result, links.collect(arc.Archive(self.path, offline=True), rows))

    def test_same_attachment_in_thumbnail_and_original(self):
        path = 'https://talk.nervos.org/uploads/default/'
        stem = '2X/a/a9993e364706816aba3e25717850c26c9cd0d89d'
        source = path+'original/'+stem+'.png'
        thumb = path+'optimized/'+stem+'_2_690x318.png'
        self.get.return_value = b'abc'
        result = links.collect(self.store, [dict(kind='link', value=x, url=self.url) for x in (source, thumb)])
        self.assertEqual(result['counts'], {'attachment_bytes': 2})
        self.get.assert_called_once_with(source)

    def test_reject_ambiguous_json_and_bad_route(self):
        for raw in [b'{"id":11,"id":22}',b'{"amount":NaN}']:
            with self.assertRaises(ValueError):
                arc.decode(raw)
        for url in ['https://etherscan.io/transaction/0x'+'a'*64,
                    'https://talk.nervos.org/t/bad', 'https://github.com/abc/xyz/../../abc']:
            self.assertIsNone(links.target(url)[1])
            self.assertNotIn(links.target(url)[0], ('transaction', 'forum'))
        url = 'https://talk.nervos.org/t/10402'
        values = links.collect(self.store, [dict(kind='link',value=url,url=self.url)])
        links.resolve(values,{},dict(transactions={},forum_links={'linked_only':{}},ethereum_events=[]))
        self.assertEqual(values['counts'], {'target_unresolved':1})
