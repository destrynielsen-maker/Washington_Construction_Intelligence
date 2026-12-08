import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

from washington_permits import pipeline
from washington_permits.collectors import COLLECTORS


class CityCollectionHoldsTest(unittest.TestCase):
    def test_held_city_sources_retain_prior_history_without_making_requests(self):
        issuers = {'City of Spokane', 'City of Yakima'}
        holds = [collector for collector in COLLECTORS if collector.name in issuers]
        self.assertEqual({hold.name for hold in holds}, issuers)

        with TemporaryDirectory() as temp:
            root = Path(temp)
            shutil.copytree('data', root / 'data')
            shutil.copytree('public', root / 'public')
            data_file = root / 'public/data/permits.json'
            prior_records = json.loads(data_file.read_bytes())['permits']
            prior_index = {(p['jurisdiction'], p['permit_number']): p['issued_date'] for p in prior_records}
            self.assertEqual(sum(issuer == 'City of Yakima' for issuer, _ in prior_index), 15)
            prior_health = json.loads((root / 'public/data/sources.json').read_bytes())['sources']
            last_success = next(item['last_success_at'] for item in prior_health if item['source'] == 'City of Yakima')
            self.assertIsNotNone(last_success)
            feed_dir = root / 'public/feeds'
            before_feeds = {
                file.name: [(item.findtext('guid'), item.findtext('pubDate'))
                            for item in ElementTree.parse(file).findall('./channel/item')]
                for file in feed_dir.glob('*.xml')
            }

            with patch.object(pipeline, 'COLLECTORS', holds), patch('requests.sessions.Session.request') as request:
                outcome = pipeline.run(root)
            request.assert_not_called()

            after_records = json.loads(data_file.read_bytes())['permits']
            self.assertEqual({(p['jurisdiction'], p['permit_number']): p['issued_date'] for p in after_records},
                             prior_index)
            after_feeds = {
                file.name: [(item.findtext('guid'), item.findtext('pubDate'))
                            for item in ElementTree.parse(file).findall('./channel/item')]
                for file in feed_dir.glob('*.xml')
            }
            self.assertEqual(after_feeds, before_feeds)
            sources = {item['source']: item for item in outcome['sources']}
            self.assertTrue(all(item['technical_status'] == 'error' and 'Automated collection paused' in item['note']
                                for item in sources.values()))
            self.assertEqual(sources['City of Yakima']['last_success_at'], last_success)
            self.assertEqual(sources['City of Yakima']['cached_records'], 15)
            self.assertIsNone(sources['City of Spokane']['last_success_at'])
            self.assertEqual(sources['City of Spokane']['cached_records'], 0)
