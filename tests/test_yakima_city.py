import csv
from datetime import date, datetime, timezone
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree

from washington_permits import pipeline
from washington_permits.collectors import yakima_city


START, END = date(2026, 11, 1), date(2026, 12, 8)
EXPECTED = {
    'B260667': '2026-11-16', 'B260914': '2026-11-02', 'B260976': '2026-11-10',
    'B261063': '2026-11-30', 'B261064': '2026-11-30', 'B261070': '2026-12-04',
    'B261037': '2026-12-04', 'B260934': '2026-11-19', 'B260760': '2026-11-18',
    **dict.fromkeys(('B260758', 'B260759', 'B260761', 'B260762', 'B260763', 'B260764'), '2026-11-17'),
}
CONTROLS = {
    'B261070': ('5804 WOOLSEY RD', 'Single Family', 1),
    'B260758': ('1506 E ALDER ST BLDG A #1-12', 'Multifamily', 12),
    'B260934': ('1109 N 2ND ST #1-3', 'Multifamily', 3),
}


def january_date(day):
    return int(datetime(2027, 1, day, tzinfo=timezone.utc).timestamp() * 1000)


class YakimaTests(unittest.TestCase):
    def test_primary_building_requires_confirmed_issuance_and_explicit_scope(self):
        row = {
            'PermitID': 'B271234', 'PermitType': 'BLD-RES-SFR', 'PermitStatus': 'ISSUED',
            'ProjectDescription': 'Construction of a new SFR with an attached garage',
            'SiteStreet': '123 Main St', 'SiteCity': 'YAKIMA', 'SubmittedOnDate': january_date(2),
        }
        permit = yakima_city._permit(row, date(2027, 1, 5))
        self.assertEqual((permit.jurisdiction, permit.units, permit.raw['official_application_date']),
                         ('City of Yakima', 1, '2027-01-02'))
        for changes in (
            {'PermitStatus': 'APPROVED'},
            {'SiteCity': 'UNINCORPORATED'},
            {'ProjectDescription': 'Garage for new SFR'},
            {'PermitType': 'BLD-COM-NEW', 'ProjectDescription': 'Mail kiosk for apartment complex'},
            {'PermitType': 'BLD-COM-NEW', 'ProjectDescription': 'BUILDING A RECREATION / LEASE OFFICE FOR APARTMENT COMPLEX.'},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(yakima_city._permit({**row, **changes}, date(2027, 1, 5)))
        with self.assertRaisesRegex(ValueError, 'address or date'):
            yakima_city._permit(row, date(2027, 1, 1))

    def test_empty_scope_is_distinct_from_missing_or_truncated_records(self):
        with patch.object(yakima_city, '_json', side_effect=[
            {'count': 0}, {'objectIdFieldName': 'OBJECTID', 'objectIds': None},
        ]):
            self.assertEqual(yakima_city.query_window(None, START, END), ({}, []))
        with patch.object(yakima_city, '_json', side_effect=[
            {'count': 2}, {'objectIdFieldName': 'OBJECTID', 'objectIds': [1]},
        ]), self.assertRaisesRegex(ValueError, 'official count and object IDs disagree'):
            yakima_city.query_window(None, START, END)
        with patch.object(yakima_city, '_json', side_effect=[
            {'count': 1}, {'objectIdFieldName': 'OBJECTID', 'objectIds': [1]}, {'features': []},
        ]), self.assertRaisesRegex(ValueError, 'feature batch was incomplete'):
            yakima_city.query_window(None, START, END)


def _published(root):
    data = json.loads((root / 'data/permits.json').read_text(encoding='utf-8'))['permits']
    return {'|'.join((p['state'], p['jurisdiction'].strip().lower(), p['permit_number'].strip().lower())):
            p['issued_date'] for p in data}


def _feeds(root):
    return {file.name: {item.findtext('guid'): item.findtext('pubDate')
                        for item in ElementTree.parse(file).findall('./channel/item')}
            for file in (root / 'feeds').glob('*.xml')}


def verify_isolated_publish(result):
    original = Path('public')
    original_feeds = _feeds(original)
    before = _published(original)
    added = {permit.key: permit.issued_date for permit in result.permits}
    with TemporaryDirectory() as temp:
        root = Path(temp)
        shutil.copytree('data', root / 'data')
        shutil.copytree(original, root / 'public')
        output = root / 'public'
        with patch.object(pipeline, 'COLLECTORS', [yakima_city.YakimaCityCollector()]), patch.object(
            yakima_city.YakimaCityCollector, 'collect', side_effect=(result, result, RuntimeError('HTTP 503')),
        ):
            first, repeat, failure = (pipeline.run(root) for _ in range(3))
        assert [item['total_collected_this_run'] for item in (first, repeat, failure)] == [15, 15, 0]
        assert failure['sources'][0]['technical_status'] == 'error'
        assert failure['sources'][0]['last_success_at'] == repeat['sources'][0]['last_success_at']
        assert _published(output) == {**before, **added}
        with (output / 'data/permits.csv').open(encoding='utf-8', newline='') as stream:
            assert {row['key']: row['issued_date'] for row in csv.DictReader(stream)} == _published(output)
        for file in ('planning.html', 'data/sepa-planning.json', 'data/sepa-planning.csv'):
            assert (original / file).read_bytes() == (output / file).read_bytes()
        feeds = _feeds(output)
        assert len(feeds) == 5 and feeds.keys() == original_feeds.keys()
        for name, prior in original_feeds.items():
            assert all(feeds[name][guid] == prior[guid] for guid in prior.keys() & feeds[name].keys())
        assert any('b261070' in guid.lower() for guid in feeds['single-family.xml'])
        assert any('b260758' in guid.lower() for guid in feeds['multifamily.xml'])


def hosted_check():
    with yakima_city.new_session() as public:
        results = [yakima_city.YakimaCityCollector().collect(public, today=END) for _ in range(2)]
        for item in results:
            assert item.observed_count == 74, item.note
            assert {p.permit_number: p.issued_date for p in item.permits} == EXPECTED, item.note
            assert all(p.contractor is None and p.owner is None for p in item.permits)
        for permit in results[0].permits:
            if permit.permit_number not in CONTROLS:
                continue
            assert (permit.address, permit.building_use, permit.units) == CONTROLS[permit.permit_number]
            query = parse_qs(urlsplit(permit.source_url).query)
            official = yakima_city._json(public, yakima_city.QUERY, where=query['where'][0],
                                         outFields=query['outFields'][0], returnGeometry='false')['features']
            assert len(official) == 1
            row = official[0]['attributes']
            assert (row['PermitID'], row['SiteStreet'].strip(), row['PermitStatus'],
                    yakima_city._calendar_date(row['IssuedOnDate']).isoformat()) == (
                        permit.permit_number, permit.address, 'ISSUED', permit.issued_date)
            print(f'{permit.permit_number} {permit.issued_date} {permit.source_url}')
    verify_isolated_publish(results[0])
    print(results[0].note)


if __name__ == '__main__':
    if sys.argv[1:] == ['--hosted-yakima-city']:
        hosted_check()
    else:
        unittest.main()
