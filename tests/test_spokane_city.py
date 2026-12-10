from collections import Counter
import csv
from datetime import date
from html import unescape
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pypdf.errors import PdfReadError
from requests.exceptions import RequestException

from washington_permits import pipeline
from washington_permits.classify import classify_permit
from washington_permits.collectors import COLLECTORS
from washington_permits.collectors.base import CollectionHold, new_session
from washington_permits.collectors.issued_reports import ReportLink, _download
from washington_permits.collectors.spokane_city import INDEX, SpokaneCityCollector, discover, parse_report
from washington_permits.dashboard import write_public_data
from washington_permits.storage import load_permits


CURRENT = ReportLink(date(2026, 11, 15), date(2026, 11, 22),
    'https://static.spokanecity.org/documents/business/statistics/daily-activity-report/2026/daily-activity-report-2026-11-23.pdf')
PRIOR = ReportLink(date(2026, 7, 26), date(2026, 8, 2),
    'https://static.spokanecity.org/documents/business/statistics/daily-activity-report/2026/daily-activity-report-2026-08-02.pdf')
TODAY = date(2026, 12, 7)
INDEX_HTML = f'<a href="{CURRENT.url}">November 22, 2026</a><a href="{PRIOR.url}">August 2, 2026</a>'
HEADER = ('Permit                   Issue Date     Owner Name                         Brief Description'
          '                             Contractor/Architect/Engineer                       # House')
REPORT_TITLE = 'City of Spokane\nDaily Activity Report\nFrom: 11/15/2026 To: 11/22/2026'
PROJECT = ('B2604501BLDC               11/16/2026   EXAMPLE OWNER                       Example Apartments'
           '                             PROJECT FIRM                                               12')
DETAIL = ('Issued                   35273.0618     3203 E 27th                        New 3 story, 12 unit apartment building.'
          '                                                       $3,000,000')


class Page:
    def __init__(self, layout, plain=''):
        self.layout = layout
        self.plain = plain

    def extract_text(self, extraction_mode=None):
        return self.layout if extraction_mode else self.plain


def pages(*, end=2):
    return [Page(f'{REPORT_TITLE}\n{HEADER}\n{PROJECT}\nPage 1 of 2', 'B2604501BLDC\n11/16/2026\n'),
            Page(f'{HEADER}\n{DETAIL}\nPage {end} of 2')]


class SpokaneCityTests(unittest.TestCase):
    def test_official_archive_link_dates_are_independent_of_filenames(self):
        mirror = INDEX_HTML.replace('static.spokanecity.org', 'example.invalid')
        self.assertEqual(discover(INDEX_HTML + mirror, TODAY), [CURRENT, PRIOR])
        self.assertEqual((CURRENT.end - PRIOR.end).days, 112)

    def test_uses_status_and_address_from_continuation_page(self):
        with patch('washington_permits.collectors.spokane_city.PdfReader') as reader:
            reader.return_value.pages = pages()
            permits, dates = parse_report(b'%test', CURRENT)
        self.assertEqual(dates, ['2026-11-16'])
        self.assertEqual(len(permits), 1)
        permit = classify_permit(permits[0])
        self.assertEqual((permit.permit_number, permit.jurisdiction, permit.classification, permit.units),
                         ('B2604501BLDC', 'City of Spokane', 'MULTIFAMILY', 12))
        self.assertEqual(permit.source_url, CURRENT.url + '#page=1')
        self.assertEqual(permit.raw['source_page'], 1)
        self.assertEqual(permit.raw['source_detail_page'], 2)
        self.assertEqual(permit.address, '3203 E 27th')
        self.assertIsNone(permit.contractor)
        self.assertIsNone(permit.owner)

        with TemporaryDirectory() as directory:
            public = Path(directory)
            write_public_data(public, [permit], [], '2026-12-08T18:00:00+00:00')
            exports = public / 'data' / 'scout-city-of-spokane'
            payload = json.loads(exports.with_suffix('.json').read_text(encoding='utf-8'))
            csv_content = exports.with_suffix('.csv').read_text(encoding='utf-8')
            csv_row, = csv.DictReader(csv_content.splitlines())
            json_row, = payload['permits']
            self.assertEqual(payload['issuer'], 'City of Spokane')
            for field in ('key', 'jurisdiction', 'permit_number', 'issued_date', 'address', 'source_url'):
                self.assertEqual(json_row[field], csv_row[field])
            self.assertEqual(json_row['source_url'], CURRENT.url + '#page=1')
            html = exports.with_suffix('.csv.html').read_text(encoding='utf-8')
            self.assertEqual(unescape(html.split('<pre>', 1)[1].split('</pre>', 1)[0]), csv_content)

    def test_held_source_fails_before_opening_a_network_session(self):
        hold = CollectionHold(SpokaneCityCollector.name, INDEX, 14, 'City permission pending')
        with patch(f'{__name__}.COLLECTORS', [hold]), patch(f'{__name__}.new_session') as session:
            with self.assertRaisesRegex(SystemExit, 'written City permission'):
                hosted_source_probe()
            session.assert_not_called()

    def test_incomplete_or_ambiguous_report_fails(self):
        with patch('washington_permits.collectors.spokane_city.PdfReader') as reader:
            reader.return_value.pages = pages(end=1)
            with self.assertRaisesRegex(ValueError, 'page sequence'):
                parse_report(b'%test', CURRENT)
            reader.return_value.pages = pages()
            reader.return_value.pages[0].plain = 'B2604502BLDC\n11/16/2026\n'
            with self.assertRaisesRegex(ValueError, 'do not reconcile'):
                parse_report(b'%test', CURRENT)

    def test_repeat_and_failed_refresh_keep_existing_permit_identity(self):
        collector = SpokaneCityCollector()
        collect = collector.collect
        with TemporaryDirectory() as directory, patch.object(pipeline, 'COLLECTORS', [collector]), \
                patch.object(collector, 'collect', side_effect=lambda: collect(session=object(), today=TODAY)), \
                patch('washington_permits.collectors.spokane_city.PdfReader') as reader, \
                patch('washington_permits.collectors.spokane_city._download') as download:
            reader.return_value.pages = pages()
            download.side_effect = [INDEX_HTML.encode(), b'%test', INDEX_HTML.encode(), b'%test',
                                    INDEX_HTML.encode(), RuntimeError('official report request returned HTTP 503')]
            root = Path(directory)
            first = pipeline.run(root)
            repeated = pipeline.run(root)
            records = load_permits(root / 'data' / 'permits.json')
            self.assertEqual(list(records), ['WA|city of spokane|b2604501bldc'])
            self.assertEqual(repeated['qualifying_stored'], first['qualifying_stored'])
            self.assertIn('latest qualifying issue date is 2026-11-16', repeated['sources'][0]['note'])
            self.assertIn('previous linked report ends 2026-08-02', repeated['sources'][0]['note'])
            failed = pipeline.run(root)
            self.assertEqual(load_permits(root / 'data' / 'permits.json'), records)
            self.assertEqual(failed['sources'][0]['technical_status'], 'error')
            self.assertEqual(failed['sources'][0]['last_success_at'], repeated['sources'][0]['last_success_at'])


def _require_source_access():
    if any(isinstance(collector, CollectionHold) and collector.name == SpokaneCityCollector.name
           for collector in COLLECTORS):
        raise SystemExit('Spokane hosted source acceptance is blocked pending written City permission '
                         'and an approved report route. No City network request was made.')


def hosted_check():
    _require_source_access()
    collector = SpokaneCityCollector()
    with new_session() as session:
        current, previous = discover(_download(session, INDEX, 2_000_000).decode('utf-8-sig'), TODAY)
        assert (current, previous) == (CURRENT, PRIOR)
        results = [collector.collect(session, today=TODAY), collector.collect(session, today=TODAY)]
        old_permits, old_dates = parse_report(_download(session, previous.url, 5_000_000), previous)
    assert len(old_dates) == 170 and old_dates[0] == '2026-07-26' and old_dates[-1] == '2026-08-02'
    assert any(p.permit_number == 'B2606037BLDC' and p.issued_date == '2026-07-27' for p in old_permits)
    for result in results:
        assert result.observed_count == 125 and result.observed_dates[0] == '2026-11-15'
        assert result.observed_dates[-1] == '2026-11-22'
        permits = {p.permit_number: classify_permit(p) for p in result.permits}
        assert len(permits) == len(result.permits) == 14
        assert all(p.qualifies and p.jurisdiction == 'City of Spokane' and not p.owner and not p.contractor
                   for p in permits.values())
        assert Counter(p.classification for p in permits.values()) == {'SINGLE_FAMILY': 10, 'MULTIFAMILY': 4}
        assert 'latest qualifying issue date is 2026-11-19' in result.note
        assert 'previous linked report ends 2026-08-02' in result.note
        for permit_id, issued, units, page in (
            ('B2604501BLDC', '2026-11-16', 12, 1), ('B2604503BLDC', '2026-11-16', 10, 2),
            ('B2607616BLDC', '2026-11-18', 9, 16), ('B2617673BLDR', '2026-11-19', 1, 21),
        ):
            permit = permits[permit_id]
            assert (permit.issued_date, permit.units, permit.source_url) == (issued, units, CURRENT.url + f'#page={page}')
            print(permit_id, issued, units, permit.source_url)
        print(result.note)
    assert results[0] == results[1]


def hosted_source_probe():
    _require_source_access()

    def confirm_archive(raw):
        discovered = discover(raw.decode('utf-8-sig'), TODAY)
        assert CURRENT in discovered, 'the archive did not expose the known official November report'
        return f'{len(discovered)} linked report periods verified'

    def confirm_pdf(raw):
        permits, dates = parse_report(raw, CURRENT)
        assert len(dates) == 125 and len(permits) == 14, 'the official report controls did not reconcile'
        controls = {(p.permit_number, p.issued_date, p.raw['source_page']) for p in permits}
        assert {('B2604501BLDC', '2026-11-16', 1), ('B2617673BLDR', '2026-11-19', 21)} <= controls
        return '125 dated IDs and 14 qualifying City records verified'

    failed = []
    for label, url, limit, check in (
        ('Archive index', INDEX, 2_000_000, confirm_archive),
        ('Exact November PDF', CURRENT.url, 5_000_000, confirm_pdf),
    ):
        try:
            # Each request starts independently using the collector's normal session.
            with new_session() as session:
                detail = check(_download(session, url, limit))
        except (RuntimeError, ValueError, PdfReadError, RequestException, AssertionError) as exc:
            failed.append(label)
            print(f'{label} failed at {url}: {exc}', flush=True)
        else:
            print(f'{label} succeeded at {url}: {detail}', flush=True)
    if failed:
        raise SystemExit('Spokane hosted source probe failed: ' + ', '.join(failed))


if __name__ == '__main__':
    if sys.argv[1:] == ['--hosted-spokane-city']:
        hosted_check()
    elif sys.argv[1:] == ['--hosted-spokane-city-source-probe']:
        hosted_source_probe()
    else:
        unittest.main()
