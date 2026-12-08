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
from washington_permits.collectors import everett as source
from washington_permits.dashboard import CSV_FIELDS, SCOUT_FIELDS


ISSUED = date(2026, 11, 24)
START = date(2026, 11, 22)
MID = date(2026, 11, 29)
END = date(2026, 12, 6)
EXPECTED = {
    'B2604-093': ('2026-11-24', '820 N BROADWAY, EVERETT, WA, 98201', 'Commercial'),
    'B2609-037': ('2026-11-24', '2229 124TH ST SE, EVERETT, WA, 98208-6623', 'Single Family'),
}


class EverettTests(unittest.TestCase):
    def setUp(self):
        self.row = {
            'permitno': 'B2609-037', 'recordid': 'EPRS:1', 'issueddate': '2026-11-24T00:00:00',
            'applieddate': '2026-09-11T00:00:00', 'approveddate': '2026-11-23T00:00:00',
            'permittype': 'RESIDENTIAL BUILDING', 'permitsubtype': 'NEW SINGLE FAMILY RESIDENCE (1-UNIT DWELLING)',
            'siteaddress': '2229 124TH ST SE, EVERETT, WA, 98208-6623', 'jobvalue': '490413',
            'permitdesc': 'CONSTRUCT 2336 SF NEW SINGLE FAMILY RESIDENCE',
        }

    def test_issue_date_and_city_location_are_required(self):
        permit = source._permit(self.row, ISSUED)
        self.assertEqual((permit.key, permit.issued_date, permit.raw['official_review_approval_date']),
                         ('WA|city of everett|b2609-037', '2026-11-24', '2026-11-23'))
        self.assertEqual(permit.raw['official_application_date'], '2026-09-11')
        self.assertEqual(permit.source_notice, source.NOTICE)
        for changes in (
            {'siteaddress': None}, {'siteaddress': '1234 UNKNOWN, EVERETT, WA, 98208'},
            {'siteaddress': '512 231ST ST, SNOHOMISH, WA, 98296'},
            {'permitsubtype': 'OTHER'}, {'permitdesc': 'NEW GARAGE FOR NEW SINGLE FAMILY RESIDENCE'},
            {'permitdesc': 'NEW SINGLE FAMILY RESIDENCE ACCESSORY DWELLING'},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(source._permit({**self.row, **changes}, ISSUED))
        with self.assertRaisesRegex(ValueError, 'after the issue date'):
            source._permit({**self.row, 'approveddate': '2026-11-25T00:00:00'}, ISSUED)

    def test_townhouse_requires_its_own_jobsite_and_supported_unit_count(self):
        row = {**self.row, 'permitno': 'RB2605-003', 'permittype': 'RESIDENTIAL BASIC',
               'permitsubtype': 'NEW TOWNHOUSE BUILDING', 'permitdesc': 'TYPE 4 - 4 UNIT TH, ATTACHED GARAGES'}
        self.assertIsNone(source._permit({**row, 'siteaddress': None}, ISSUED))
        self.assertEqual(source._permit(row, ISSUED).units, 4)
        self.assertIsNone(source._permit({**row, 'permitdesc': '4 UNIT DESIGN REVIEW ONLY'}, ISSUED))

    def test_empty_recount_and_incomplete_duplicate_or_shifted_rows(self):
        with patch.object(source, '_json', side_effect=[[{'n': '0'}], [{'n': '0'}]]):
            self.assertEqual(source.query_window(None, START, MID), ({}, []))
        for pages, reason in (
            ([[{'n': '2'}], [self.row]], 'published query count'),
            ([[{'n': '2'}], [self.row, self.row]], 'duplicate'),
            ([[{'n': '1'}], [{**self.row, 'issueddate': '2026-11-29T00:00:00'}]], 'out-of-scope'),
            ([[{'n': '1'}], [self.row], [{'n': '2'}]], 'changed during collection'),
        ):
            with self.subTest(reason=reason), patch.object(source, '_json', side_effect=pages):
                with self.assertRaisesRegex(ValueError, reason):
                    source.query_window(None, START, MID)


def _published(root):
    payload = json.loads((root / 'data/permits.json').read_text(encoding='utf-8'))
    return {f"{row['state']}|{row['jurisdiction'].lower()}|{row['permit_number'].lower()}": row
            for row in payload['permits']}


def _feeds(root):
    return {path.name: {item.findtext('guid'): (item.findtext('pubDate'), item.findtext('description'))
                       for item in ElementTree.parse(path).findall('./channel/item')}
            for path in (root / 'feeds').glob('*.xml')}


def verify_isolated_publish(result):
    original = Path('public')
    prior, prior_feeds = _published(original), _feeds(original)
    added = {permit.key: permit for permit in result.permits}
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        shutil.copytree('data', root / 'data')
        output = root / 'public'
        shutil.copytree(original, output)
        with patch.object(pipeline, 'COLLECTORS', [source.EverettCollector()]), patch.object(
            source.EverettCollector, 'collect', side_effect=(result, result, RuntimeError('HTTP 503'))
        ):
            first, repeat, failed = (pipeline.run(root) for _ in range(3))
        assert [entry['total_collected_this_run'] for entry in (first, repeat, failed)] == [2, 2, 0]
        assert failed['sources'][0]['technical_status'] == 'error'
        assert failed['sources'][0]['last_success_at'] == repeat['sources'][0]['last_success_at']
        current = _published(output)
        assert current.keys() == prior.keys() | added.keys()
        assert all(current[key]['issued_date'] == prior[key]['issued_date'] for key in prior)
        assert all((current[key]['raw'] or {}).get('source_notice') == (prior[key]['raw'] or {}).get('source_notice')
                   for key in prior)
        for key, permit in added.items():
            assert current[key]['issued_date'] == permit.issued_date and current[key]['address'] == permit.address
            assert current[key]['raw']['source_notice'] == source.NOTICE
        with (output / 'data/permits.csv').open(encoding='utf-8', newline='') as stream:
            reader = csv.DictReader(stream)
            assert reader.fieldnames == ['key', *CSV_FIELDS, 'source_notice']
            rows = {row['key']: row for row in reader}
        assert rows.keys() == current.keys()
        assert all(rows[key]['issued_date'] == item['issued_date'] for key, item in current.items())
        assert all(rows[key]['source_notice'] == ((item['raw'] or {}).get('source_notice') or '')
                   for key, item in current.items())
        with (output / 'data/scout-city-of-everett.csv').open(encoding='utf-8', newline='') as stream:
            scout_csv = csv.DictReader(stream)
            assert scout_csv.fieldnames == ['key', *SCOUT_FIELDS]
            scout_rows = {row['key']: row for row in scout_csv}
        scout = json.loads((output / 'data/scout-city-of-everett.json').read_text(encoding='utf-8'))
        assert scout['issuer'] == 'City of Everett'
        assert scout_rows.keys() == added.keys()
        assert all(scout_rows[row['key']]['source_notice'] == row['source_notice'] == source.NOTICE
                   and scout_rows[row['key']]['issued_date'] == row['issued_date'] for row in scout['permits'])
        assert all((original / file).read_bytes() == (output / file).read_bytes()
                   for file in ('planning.html', 'data/sepa-planning.json', 'data/sepa-planning.csv'))
        feeds = _feeds(output)
        assert len(feeds) == 5 and feeds.keys() == prior_feeds.keys()
        for name, earlier in prior_feeds.items():
            assert all(feeds[name][key] == earlier[key] for key in earlier.keys() & feeds[name].keys())
            assert earlier.keys() - feeds[name].keys() <= current.keys()
            assert all(source.NOTICE in feeds[name][key][1] for key in feeds[name].keys() & added.keys())
        assert feeds['single-family.xml'].keys() & added.keys() == {'WA|city of everett|b2609-037'}
        assert feeds['commercial.xml'].keys() & added.keys() == {'WA|city of everett|b2604-093'}
        assert not feeds['multifamily.xml'].keys() & added.keys()


def _permit_facts(permits):
    return {permit.permit_number: (permit.issued_date, permit.address, permit.building_use) for permit in permits}


def hosted_check():
    with source.new_session() as public:
        public.mount(source.HOST + '/', source.HTTPAdapter(max_retries=0))
        first_dates, first = source.query_window(public, START, MID)
        second_dates, second = source.query_window(public, MID, END)
        assert (len(first_dates), len(second_dates)) == (11, 12)
        assert not first_dates.keys() & second_dates.keys()
        assert not second and second_dates.get('RB2605-003') == '2026-12-01'
        run = source.EverettCollector().collect(public, today=date(2026, 12, 8))
        assert run.observed_count == 23 and _permit_facts(run.permits) == _permit_facts(first) == EXPECTED
        for permit in run.permits:
            assert permit.owner is None and permit.contractor is None and permit.source_notice == source.NOTICE
            params = dict(parse_qsl(urlsplit(permit.source_url).query))
            official, = source._json(public, source.RESOURCE, params)
            assert (official['permitno'], source._day(official['issueddate']).isoformat(),
                    ' '.join(official['siteaddress'].upper().split()), official['permitsubtype']) == (
                        permit.permit_number, permit.issued_date, permit.address, permit.raw['source_subtype']
                    )
            assert source._day(official['approveddate']).isoformat() == '2026-11-23'
            print(permit.permit_number, permit.issued_date, permit.source_url)
        control, = source._json(public, source.RESOURCE, {'permitno': 'RB2605-003', '$select': source.EVIDENCE_FIELDS})
        assert not control.get('siteaddress') and control['permitsubtype'] == 'NEW TOWNHOUSE BUILDING'
    verify_isolated_publish(run)
    print(run.note)


if __name__ == '__main__':
    if sys.argv[1:] == ['--hosted-everett']:
        hosted_check()
    else:
        unittest.main()
