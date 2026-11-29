from datetime import date
from unittest import TestCase

from washington_permits.classify import classify_permit
from washington_permits.collectors.okanogan_county import INDEX, discover, parse


NOVEMBER = date(2026, 11, 1)
TODAY = date(2026, 11, 28)
WEEK_ONE = '/DocumentCenter/View/9168/112026-WEEK-1-WEB-Report'
WEEK_TWO = '/DocumentCenter/View/9169/112026-WEEK-2-WEB-Report'
URL = 'https://www.okanogancounty.gov' + WEEK_ONE
HEADER = ('Okanogan County Building Permits Issued for the WEEK 1 of NOVEMBER\n2-6, 2026\n'
          'Date1 Area City Permit # Building Type Replace Parcel # Permit Fee Plan Check Valuation SQ FT\n')
FOOTER = 'Page 1 of 1Okanogan County Building Dept 123 North 5th\n'


def row(number, scope='STICK FRAME', issued='11/4/2026'):
    return f'{issued} CENTRAL TEST TOWN {number} {scope} 1122334455 $3,720.00 $1,674.00 $565,904.00 5835\n'


class OkanoganCountyTests(TestCase):
    def test_discovery_uses_two_current_county_weekly_documents_and_excludes_monthly(self):
        html = (f'<a href="{WEEK_ONE}">112026 WEEK 1 WEB Report</a>'
                '<a href="/DocumentCenter/View/9167/102026-WEB-Monthly-Report">102026 WEB Monthly Report</a>'
                '<a href="https://example.org/DocumentCenter/View/1/112026-WEEK-5-WEB-Report">112026 WEEK 5 WEB Report</a>'
                f'<a href="{WEEK_TWO}">112026 WEEK 2 WEB Report</a>')
        selected = discover(html, TODAY)
        self.assertEqual([(month, week) for month, week, _ in selected], [(NOVEMBER, 2), (NOVEMBER, 1)])
        self.assertTrue(all(url.startswith(INDEX.split('/374')[0]) for _, _, url in selected))

    def test_conservative_scope_includes_primary_dwellings_and_keeps_parcel_as_parcel(self):
        body = ('SINGLE FAMILY DWELLING\n' + row('26-0001') + row('26-0002', 'ADU-SF')
                + row('26-0003', 'STICK FRAME Y') + 'RESIDENTIAL ACCESSORY STRUCTURE\n' + row('26-0004'))
        permits, observed, end = parse([HEADER + body + FOOTER], NOVEMBER, 1, TODAY, URL, 'fixture')
        self.assertEqual(len(observed), 4)
        self.assertEqual(end, date(2026, 11, 6))
        permit, = permits
        self.assertEqual(permit.key, 'WA|okanogan county|26-0001')
        self.assertEqual(classify_permit(permit).classification, 'SINGLE_FAMILY')
        self.assertEqual((permit.address, permit.contractor, permit.valuation), ('Parcel 1122334455 · Test Town', None, 565904))
        self.assertEqual(permit.raw['square_feet'], 5835)
        self.assertEqual(permit.source_url, URL + '#page=1')

    def test_rejects_rows_at_wrong_date_duplicate_identity_and_bad_pdf_headers(self):
        valid = 'SINGLE FAMILY DWELLING\n' + row('26-0001')
        conflicts = (
            HEADER + valid + row('26-0001') + FOOTER,
            HEADER + valid + row('26-0002', issued='11/9/2026') + FOOTER,
            HEADER.replace('Permits Issued', 'Applications Received') + valid + FOOTER,
            HEADER + valid + FOOTER.replace('Page 1 of 1', 'Page 1 of 2'),
        )
        for text in conflicts:
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse([text], NOVEMBER, 1, TODAY, URL, 'fixture')
