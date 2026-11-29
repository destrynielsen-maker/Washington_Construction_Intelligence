import csv
import json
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
