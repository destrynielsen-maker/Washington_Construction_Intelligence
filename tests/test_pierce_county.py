import csv
from datetime import date
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit
from xml.etree import ElementTree

from washington_permits import pipeline
from washington_permits.collectors import pierce_county as source
from washington_permits.dashboard import CSV_FIELDS, SCOUT_FIELDS


START = date(2026, 11, 22)
MID = date(2026, 11, 29)
END = date(2026, 12, 6)
EXPECTED = {
    '1077712': ('2026-11-23', '15306 210TH AVCT E'),
    '1077864': ('2026-11-23', '1726 CHANNEL RD E'),
    '1078748': ('2026-11-23', '20623 23RD AVENUE CT E'),
    '1078896': ('2026-11-24', '14637 207TH AVENUE CT E'),
    '1079084': ('2026-11-24', '13910 186TH ST E'),
    '1070734': ('2026-11-30', '15304 46TH AVCT E'),
}


class PierceTests(unittest.TestCase):
    def setUp(self):
        self.row = {
            'objectid': '1', 'applicationnumber': '1234567', 'applicationdept': source.DEPARTMENT,
            'applicationtype': source.TYPES[0], 'applicationstatus': 'Issued',
            'issueddate': '2026-11-23T12:10:00.000Z', 'applicationdate': '2026-10-08T10:00:00.000Z',
            'worktype': 'New Structure', 'buildingtype': 'House/plex', 'housingtype': 'Standard',
            'workdescription': 'Construct 2-story 4-bdrm Single Family Residence',
            'siteaddress': '205 1ST AV E', 'dwellingunits': '1', 'buildingvaluation': '750000',
        }

    def test_new_primary_home_requires_explicit_scope_and_an_unambiguous_site(self):
        issued = date(2026, 11, 23)
        permit = source._permit(self.row, issued)
        self.assertEqual((permit.key, permit.issued_date, permit.raw['official_application_date']),
                         ('WA|pierce county|1234567', '2026-11-23', '2026-10-08'))
        for changes in (
            {'applicationstatus': 'Approved'},
            {'worktype': 'Remodel'},
            {'applicationtype': source.TYPES[1]},
            {'housingtype': 'Accessory Dwelling Unit'},
            {'workdescription': 'Construct garage to serve new single-family residence'},
            {'workdescription': 'Construct detached pool changing room with kitchenette'},
            {'siteaddress': '205XXX 1ST AV E'},
            {'siteaddress': '205 1ST AV E PLEASE SEE ADDRESS NOTE'},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(source._permit({**self.row, **changes}, issued))

    def test_zero_results_and_incomplete_or_duplicate_pages_are_distinct(self):
        with patch.object(source, '_json', side_effect=[[{'n': '0'}], [{'n': '0'}]]):
            self.assertEqual(source.query_window(None, START, MID), ({}, []))
        with patch.object(source, '_json', side_effect=[[{'n': '2'}], [self.row]]):
            with self.assertRaisesRegex(ValueError, 'query count'):
                source.query_window(None, START, MID)
        with patch.object(source, '_json', side_effect=[[{'n': '2'}], [self.row, self.row]]):
            with self.assertRaisesRegex(ValueError, 'duplicate'):
                source.query_window(None, START, MID)


def _published(root):
    permits = json.loads((root / 'data/permits.json').read_text(encoding='utf-8'))['permits']
    return {'|'.join((p['state'], p['jurisdiction'].strip().lower(), p['permit_number'].strip().lower())): p
            for p in permits}


def _feeds(root):
    return {file.name: {item.findtext('guid'): (item.findtext('pubDate'), item.findtext('description'))
                        for item in ElementTree.parse(file).findall('./channel/item')}
            for file in (root / 'feeds').glob('*.xml')}


def verify_isolated_publish(result):
    original = Path('public')
    prior_feeds, prior = _feeds(original), _published(original)
    added = {permit.key: permit.issued_date for permit in result.permits}
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        shutil.copytree('data', root / 'data')
        output = root / 'public'
        shutil.copytree(original, output)
        with patch.object(pipeline, 'COLLECTORS', [source.PierceCountyCollector()]), patch.object(
            source.PierceCountyCollector, 'collect', side_effect=(result, result, RuntimeError('HTTP 503'))
        ):
            first, repeat, failure = (pipeline.run(root) for _ in range(3))
        assert [entry['total_collected_this_run'] for entry in (first, repeat, failure)] == [len(added), len(added), 0]
        assert failure['sources'][0]['technical_status'] == 'error'
        assert failure['sources'][0]['last_success_at'] == repeat['sources'][0]['last_success_at']
        current = _published(output)
        assert current.keys() == prior.keys() | added.keys()
        assert all(current[key]['issued_date'] == prior[key]['issued_date'] for key in prior)
        assert all(current[key]['issued_date'] == issued and current[key]['raw']['source_notice'] == source.NOTICE
                   for key, issued in added.items())
        with (output / 'data/permits.csv').open(encoding='utf-8', newline='') as stream:
            reader = csv.DictReader(stream)
            assert reader.fieldnames == ['key', *CSV_FIELDS, 'source_notice']
            rows = {row['key']: row for row in reader}
        assert rows.keys() == current.keys()
        assert all(rows[key]['issued_date'] == item['issued_date'] for key, item in current.items())
        assert all(rows[key]['source_notice'] == (source.NOTICE if key in added else '') for key in rows)
        with (output / 'data/scout-pierce-county.csv').open(encoding='utf-8', newline='') as stream:
            reader = csv.DictReader(stream)
            assert reader.fieldnames == ['key', *SCOUT_FIELDS]
            scout_csv = {row['key']: row['source_notice'] for row in reader}
        scout = json.loads((output / 'data/scout-pierce-county.json').read_text(encoding='utf-8'))
        assert scout['issuer'] == 'Pierce County'
        assert scout_csv == {row['key']: row['source_notice'] for row in scout['permits']}
        assert scout_csv == dict.fromkeys(added, source.NOTICE)
        assert all((original / file).read_bytes() == (output / file).read_bytes()
                   for file in ('planning.html', 'data/sepa-planning.json', 'data/sepa-planning.csv'))
        feeds = _feeds(output)
        assert len(feeds) == 5 and feeds.keys() == prior_feeds.keys()
        for name, earlier in prior_feeds.items():
            assert all(feeds[name][key] == earlier[key] for key in earlier.keys() & feeds[name].keys())
            assert earlier.keys() - feeds[name].keys() <= current.keys()
            assert all(source.NOTICE in feeds[name][key][1] for key in feeds[name].keys() & added.keys())
        assert 'WA|pierce county|1070734' in feeds['single-family.xml']
        assert not (feeds['commercial.xml'].keys() & added.keys() or feeds['multifamily.xml'].keys() & added.keys())


def hosted_check():
    with source.new_session() as public:
        public.mount(source.HOST + '/', source.HTTPAdapter(max_retries=0))
        first_dates, first = source.query_window(public, START, MID)
        second_dates, second = source.query_window(public, MID, END)
        assert (len(first_dates), len(second_dates)) == (43, 58)
        assert not (first_dates.keys() & second_dates.keys())
        assert {p.permit_number: (p.issued_date, p.address) for p in first + second} == EXPECTED
        run = source.PierceCountyCollector().collect(public, today=date(2026, 12, 8))
        assert run.observed_count == 101 and {p.permit_number: (p.issued_date, p.address) for p in run.permits} == EXPECTED
        for permit in run.permits:
            assert permit.owner is None and permit.contractor is None and permit.source_notice == source.NOTICE
            assert permit.raw['official_application_date'] < permit.issued_date
            params = dict(parse_qsl(urlsplit(permit.source_url).query))
            official, = source._json(public, source.RESOURCE, params)
            assert (official['applicationnumber'], source._day(official['issueddate']).isoformat(),
                    ' '.join(official['siteaddress'].upper().split()), official['applicationstatus']) == (
                        permit.permit_number, permit.issued_date, permit.address, permit.status
                    )
            print(permit.permit_number, permit.issued_date, permit.source_url)
    verify_isolated_publish(run)
    print(run.note)


if __name__ == '__main__':
    if sys.argv[1:] == ['--hosted-pierce-county']:
        hosted_check()
    else:
        unittest.main()
