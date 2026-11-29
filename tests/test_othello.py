from datetime import date
import json
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import quote
from urllib.robotparser import RobotFileParser

from washington_permits.classify import classify_permit
from washington_permits.collectors import othello
from washington_permits.collectors.issued_reports import ReportLink


def report_url(year, filename):
    folder = f'{othello.ROOT}/Building Permit Reports {year}'
    return f'{othello.HOST}/media/{quote(folder)}/{filename}'


def folder_payload(name='', *, files=(), years=()):
    return {'root_media_folder': othello.ROOT, 'current_folder': name,
            'current_media_folder_path': f'{othello.ROOT}/{name}' if name else othello.ROOT,
            'in_root_folder': not name, 'number_of_items_in_folder': len(files), 'media': list(files),
            'folders': [{'name': f'Building Permit Reports {year}'} for year in years]}


def issued_row(number, subtype, code, *, issued='09/28/2026', description='Work details'):
    return '  '.join((number, '100 Test Road', 'Private contractor sample', description, subtype,
                     code, '248,062.93$', issued, '7,707.10$'))


def report_page(*rows, count=None, title='September 2026 Building Permit Report', header=othello.HEADER):
    printed_count = len(rows) if count is None else count
    layout = '\n'.join((title, '  '.join(header), *rows, f'Total  {printed_count}'))
    return [(layout, layout)]


class OthelloReportsTests(TestCase):
    def setUp(self):
        self.report = ReportLink(date(2026, 9, 1), date(2026, 9, 30), report_url(2026, '2026.09'))
        self.primary = issued_row('BLD2026-0088', 'Single Family Residence', 'RESI-SING-NEW')

    def test_scope_keeps_only_verified_primary_dwelling_and_no_personal_fields(self):
        rows = report_page(self.primary,
                           issued_row('BLD2026-0076', 'Accessory Dwelling Unit', 'RESI-ACCE-NEW'),
                           issued_row('BLD2026-0085', 'Storage', 'COMM-STOR-NEW', description='New Construction Shop'),
                           issued_row('BLD2026-0091', 'Re-Roof', 'RESI-RE-R-NEW', description='Example RESI-SING-NEW'))
        permits, issued = othello._parse(rows, self.report, 'sha-proof')
        self.assertEqual(len(issued), 4)
        permit, = map(classify_permit, permits)
        self.assertEqual((permit.key, permit.classification, permit.status, permit.units, permit.valuation),
                         ('WA|othello|bld2026-0088', 'SINGLE_FAMILY', 'Issued', 1, 248062.93))
        self.assertTrue(permit.qualifies)
        self.assertEqual(permit.issued_date, '2026-09-28')
        self.assertEqual(permit.source_url, report_url(2026, '2026.09') + '#page=1')
        self.assertEqual(permit.raw['source_pdf_sha256'], 'sha-proof')
        self.assertIsNone(permit.contractor)
        self.assertIsNone(permit.owner)
        self.assertNotIn('Private contractor sample', repr(permit.to_dict()))

    def test_parse_fails_for_bad_scope_period_header_identity_and_total(self):
        bad = {
            'month title': report_page(self.primary, title='August 2026 Building Permit Report'),
            'month date': report_page(self.primary.replace('09/28/2026', '10/28/2026')),
            'missing date label': report_page(self.primary, header=othello.HEADER[:-2] + ('Application Date', 'Total Permit Fees')),
            'duplicate ID': report_page(self.primary, self.primary),
            'inconsistent total': report_page(self.primary, count=2),
            'conflicting subtype': report_page(self.primary.replace('Single Family Residence', 'Accessory Dwelling Unit')),
        }
        for name, pages in bad.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                othello._parse(pages, self.report, 'sha-proof')
        layout, plain = report_page(self.primary)[0]
        with self.assertRaisesRegex(ValueError, 'IDs or printed report total'):
            othello._parse([(layout, plain.replace('BLD2026-0088', 'BLD2026-0001'))], self.report, 'sha-proof')

    def test_zero_count_is_explicit_and_still_requires_the_header(self):
        self.assertEqual(othello._parse(report_page(count=0), self.report, 'sha-proof'), ([], {}))
        with self.assertRaises(ValueError):
            othello._parse(report_page(count=0, header=()), self.report, 'sha-proof')

    def test_discovery_uses_exact_public_widget_paths_and_supports_year_rollover(self):
        index = (f'<div data-evo_media_folder_id="{othello.FOLDER_ID}" '
                 f'class="{" ".join(othello.WIDGET_CLASSES)}"></div>').encode()
        current = 'Building Permit Reports 2026'
        prior = 'Building Permit Reports 2025'
        bodies = {othello.INDEX: index, othello._folder_url(): json.dumps(folder_payload(years=(2025, 2026))).encode(),
                  othello._folder_url(current): json.dumps(folder_payload(current, files=(
                      {'name': '202601.pdf', 'frontend_url': report_url(2026, '202601.pdf')},))).encode(),
                  othello._folder_url(prior): json.dumps(folder_payload(prior, files=(
                      {'name': '2025.12', 'frontend_url': report_url(2025, '2025.12')},))).encode()}
        with patch.object(othello, '_download', side_effect=lambda _, url, limit: bodies[url]) as download:
            rules = RobotFileParser()
            rules.parse(['User-agent: *', 'Allow: /'])
            reports = othello._discover(None, rules, date(2026, 2, 10))
        self.assertEqual([report.end for report in reports], [date(2026, 1, 31), date(2025, 12, 31)])
        self.assertEqual([report.url for report in reports], [report_url(2026, '202601.pdf'), report_url(2025, '2025.12')])
        self.assertEqual([call.args[1] for call in download.call_args_list], list(bodies))

    def test_discovery_rejects_duplicate_period_and_mismatched_path_or_origin(self):
        folder = 'Building Permit Reports 2026'
        today = date(2026, 11, 28)
        known = {'name': '2026.09', 'frontend_url': report_url(2026, '2026.09')}
        invalid = (
            (known, {'name': '202609.pdf', 'frontend_url': report_url(2026, '202609.pdf')}),
            ({**known, 'frontend_url': known['frontend_url'].replace('www.othellowa.gov', 'example.test')},),
            ({**known, 'frontend_url': report_url(2026, '2026.10')},),
            ({**known, 'frontend_url': known['frontend_url'] + '?alias=1'},),
        )
        for files in invalid:
            with self.subTest(files=files), self.assertRaises(ValueError):
                othello._year_reports(folder_payload(folder, files=files), folder, 2026, today)

    def test_respects_publisher_rules_before_requesting_the_blocked_index(self):
        with patch.object(othello, '_download', return_value=b'User-agent: *\nDisallow: /building-permit-reports\n') as download:
            with self.assertRaisesRegex(ValueError, 'crawler rules disallow'):
                othello.OthelloPermitCollector().collect(object(), today=date(2026, 11, 28))
        self.assertEqual(download.call_count, 1)
        self.assertEqual(download.call_args.args[1], othello.HOST + '/robots.txt')
