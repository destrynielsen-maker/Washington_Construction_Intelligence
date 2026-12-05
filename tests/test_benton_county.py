from collections import Counter
from datetime import date
import unittest

from washington_permits.classify import classify_permit
from washington_permits.collectors.benton_county import FIELDS, INDEX, _annual_archive, discover, parse


TODAY = date(2026, 11, 28)
HOST = 'https://www.bentoncountywa.gov'
ANNUAL = INDEX.replace('index.php', 'building_reports_2026.php')
FOLDER = ('Documents/Departments/Community Development/Building Division/Monthly Activity Reports/'
          'Building Reports 2026/')
OCTOBER_PATH = FOLDER + 'October.pdf?t=202611041829230'
SEPTEMBER_PATH = FOLDER + 'September.pdf?t=202610151624440'
COLUMNS = dict(zip(FIELDS, (19.8, 61.9, 119.0, 155.8, 217.8, 308.7, 360.5, 389.3, 489.1, 630.5, 669.9)))
HEADER = [(x, field) for field, x in COLUMNS.items()]
DIGEST = '1' * 64


def asset(label, href):
    return f'<a href="{href}" aria-label="{label}"><i class="download"></i></a>'


def report():
    return discover(asset('October 2026 PDF', OCTOBER_PATH), TODAY)[0]


def row(number, type_code='SFD', date_issued='10-26-2026', description='New single family dwelling',
        contractor='Example Contractor LLC'):
    values = (date_issued, number, type_code, '117801000009003', '1000 Example Avenue', 'KENNEWICK', '99337',
              'Example owner', description, '289,000.00', contractor)
    return [(x, value) for value, x in zip(values, COLUMNS.values())]


def total(count, label='GRAND TOTAL'):
    return [(COLUMNS['Date Issued'], label), (COLUMNS['Permit #'], str(count))]


class BentonCountyTests(unittest.TestCase):
    def test_published_annual_archive_survives_january_rollover(self):
        html = (f'<a href="{ANNUAL}">Building Reports 2026</a>'
                f'<a href="{ANNUAL.replace("2026", "2027")}">Building Reports 2027</a>')
        self.assertEqual(_annual_archive(html, date(2027, 1, 15)), ANNUAL)
        self.assertEqual(_annual_archive(html, date(2027, 2, 15)), ANNUAL.replace('2026', '2027'))

    def test_discovers_only_matched_county_download_links(self):
        html = (asset('October 2026 PDF', OCTOBER_PATH) + asset('September 2026 PDF', SEPTEMBER_PATH)
                + asset('October 2026 PDF', 'https://other.invalid/' + OCTOBER_PATH)
                + asset('November 2026 PDF', OCTOBER_PATH))
        reports = discover(html, TODAY)
        self.assertEqual([link.start.month for link in reports], [10, 9])
        self.assertEqual(reports[0].end.isoformat(), '2026-10-31')
        self.assertEqual(reports[0].url, HOST + '/' + OCTOBER_PATH.replace(' ', '%20'))
        conflict = asset('October 2026 PDF', OCTOBER_PATH.replace('202611041829230', '202611050000000'))
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            discover(html + conflict, TODAY)

    def test_preserves_county_issuer_and_verifies_only_new_primary_types(self):
        residential = row('BLDR-2026-0094')
        residential.insert(-2, (COLUMNS['Description of Work'], 'WITH ATTACHED GARAGE'))
        commercial = row('40037', 'NC', description='NEW WAREHOUSE BUILDING', contractor='OWNER')
        excluded = row('PLBR- 2026-0027', 'SOB', '10-14-2026', 'WATER HEATER REPLACEMENT')
        partial = row('BLDC-2026-0007', 'NC', description='FOUNDATION WORK ONLY')
        bad_date = row('BLDR-2026-0182', 'DRA', '10-29-2029', 'REMODEL')
        records, dated, skipped = parse([HEADER + residential + excluded + total(2, 'TOTAL'),
                                         commercial + partial + bad_date + total(5)], report(), DIGEST)
        self.assertEqual([p.permit_number for p in records], ['BLDR-2026-0094', '40037'])
        self.assertEqual({number for number, _ in dated}, {'BLDR-2026-0094', 'PLBR-2026-0027', '40037', 'BLDC-2026-0007'})
        self.assertEqual(skipped, 1)
        self.assertTrue(all(p.jurisdiction == 'Benton County' for p in records))
        self.assertEqual(records[0].address, '1000 Example Avenue, KENNEWICK, WA 99337')
        self.assertEqual(records[0].project_name, 'New single family dwelling WITH ATTACHED GARAGE')
        self.assertEqual(records[0].valuation, 289000)
        self.assertEqual(records[0].source_url, report().url + '#page=1')
        self.assertEqual(records[1].source_url, report().url + '#page=2')
        self.assertIsNone(records[1].contractor)
        self.assertEqual(Counter(classify_permit(p).classification for p in records),
                         {'SINGLE_FAMILY': 1, 'COMMERCIAL': 1})

    def test_unverified_sob_id_counts_toward_total_but_not_coverage(self):
        valid = row('BLDR-2026-0094')
        unverified = row('MECR-22026-0073', 'SOB')
        permits, observed, skipped = parse([HEADER + valid + unverified + total(2)], report(), DIGEST)
        self.assertEqual([p.permit_number for p in permits], ['BLDR-2026-0094'])
        self.assertEqual(observed, [('BLDR-2026-0094', '2026-10-26')])
        self.assertEqual(skipped, 1)
        for contents in (unverified + unverified + total(2),
                         valid + unverified + total(1),
                         row('MECR-22026-0073', 'SFD') + total(1)):
            with self.assertRaises(ValueError):
                parse([HEADER + contents], report(), DIGEST)

    def test_rejects_duplicate_rows_bad_scoped_issuance_and_wrong_grand_total(self):
        valid = row('BLDR-2026-0094')
        wrong = row('BLDR-2026-0095', date_issued='10-29-2029')
        for contents in (valid + total(2), valid + valid + total(2), wrong + total(1),
                         valid + total(1) + wrong):
            with self.assertRaises(ValueError):
                parse([HEADER + contents], report(), DIGEST)
