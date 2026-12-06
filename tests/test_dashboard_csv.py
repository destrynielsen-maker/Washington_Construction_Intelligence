import csv
import json
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from washington_permits.dashboard import write_public_data
from washington_permits.models import Permit


class DashboardCsvTests(TestCase):
    def test_csv_matches_dashboard_scope_and_safely_writes_source_text(self):
        issued = Permit('WA', 'Pasco', 'B26-1325', '2026-11-25', classification='SINGLE_FAMILY',
                        qualifies=True, valuation=480000.25, contractor=' =SUM(1,2)',
                        project_name='Home, "Phase I"', source_url='https://example.test/permit')
        excluded = Permit('WA', 'Pasco', 'B26-1300', '2026-11-20')
        with TemporaryDirectory() as directory:
            root = Path(directory)
            write_public_data(root, [issued, excluded], [], '2026-11-28T17:00:00+00:00')
            dashboard = json.loads((root / 'data' / 'permits.json').read_text(encoding='utf-8'))['permits']
            with (root / 'data' / 'permits.csv').open(encoding='utf-8', newline='') as stream:
                row, = csv.DictReader(stream)
            self.assertEqual([record['permit_number'] for record in dashboard], [row['permit_number']])
            self.assertEqual((row['key'], row['issued_date'], row['source_url']),
                             (issued.key, issued.issued_date, issued.source_url))
            self.assertEqual((row['valuation'], row['project_name'], row['contractor'], row['units']),
                             ('480000.25', 'Home, "Phase I"', "' =SUM(1,2)", ''))

    def test_eastern_scout_exports_follow_qualified_source_dates_and_render_csv(self):
        active = Permit('WA', 'Spokane County', 'B2606298', '2026-12-03',
                        qualifies=True, project_name='Home <Site>', status='ISSUED')
        old = Permit('WA', 'Spokane County', 'B2600100', '2026-08-01', qualifies=True)
        west = Permit('WA', 'Seattle', 'S-1', '2026-12-03', qualifies=True)
        unqualified = Permit('WA', 'Spokane County', 'B2606301', '2026-12-04')
        with TemporaryDirectory() as folder:
            root = Path(folder)
            write_public_data(root, [active, old, west, unqualified], [], '2026-12-05T18:00:00+00:00')
            data = root / 'data'
            permits = json.loads((data / 'permits.json').read_text(encoding='utf-8'))['permits']
            self.assertEqual([p['permit_number'] for p in permits], [active.permit_number, old.permit_number, west.permit_number])
            scoped = json.loads((data / 'scout-spokane-county.json').read_text(encoding='utf-8'))
            row, = scoped['permits']
            raw = (data / 'scout-spokane-county.csv').read_text(encoding='utf-8')
            csv_row, = csv.DictReader(raw.splitlines())
            self.assertEqual((row['key'], row['issued_date'], row['status']),
                             (active.key, active.issued_date, active.status))
            self.assertEqual(csv_row['key'], row['key'])
            html = (data / 'scout-spokane-county.csv.html').read_text(encoding='utf-8')
            self.assertIn('Home &lt;Site&gt;', html)
            self.assertEqual(unescape(html.split('<pre>', 1)[1].split('</pre>', 1)[0]), raw)
            self.assertFalse((data / 'scout-seattle.json').exists())
            self.assertIn('scout-spokane-county.json', (data / 'scout-index.html').read_text(encoding='utf-8'))

    def test_vancouver_commercial_scout_exports_match_issued_ids(self):
        permit = Permit('WA', 'Vancouver', 'CMI-300001', '2026-11-19', classification='COMMERCIAL',
                        qualifies=True, status='Issued', source_url='https://example.test/report.xlsx')
        with TemporaryDirectory() as folder:
            root = Path(folder)
            write_public_data(root, [permit], [], '2026-12-06T18:00:00+00:00')
            data = root / 'data'
            index = (data / 'scout-index.html').read_text(encoding='utf-8')
            self.assertIn('<h1>Washington permit exports for Scout</h1>', index)
            for filename in ('scout-vancouver.json', 'scout-vancouver.csv', 'scout-vancouver.csv.html'):
                self.assertIn(filename, index)
            payload = json.loads((data / 'scout-vancouver.json').read_text(encoding='utf-8'))
            json_row, = payload['permits']
            csv_row, = csv.DictReader((data / 'scout-vancouver.csv').read_text(encoding='utf-8').splitlines())
            for field, value in (('key', permit.key), ('issued_date', permit.issued_date),
                                 ('source_url', permit.source_url), ('status', permit.status)):
                self.assertEqual(json_row[field], value)
                self.assertEqual(csv_row[field], value)
