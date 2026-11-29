from datetime import date
import unittest

from washington_permits.classify import classify_permit
from washington_permits.collectors.issued_reports import ReportLink
from washington_permits.collectors import kittitas_county as kittitas


ARCHIVE_PATH = '/uploads/cds/building/permit-reports'
SEPTEMBER = ReportLink(date(2026, 9, 1), date(2026, 9, 30),
                       f'https://www.co.kittitas.wa.us{ARCHIVE_PATH}/2026//20260901.pdf')
OCTOBER = ReportLink(date(2026, 10, 1), date(2026, 10, 31),
                     f'https://www.co.kittitas.wa.us{ARCHIVE_PATH}/2026//20261001.pdf')
X = (40, 100, 200, 300, 410, 470, 510, 620, 670)
HEADING = (kittitas.TITLE, '9/1/2026 - 9/30/2026')


def row(*cells):
    return [(x, value) for x, value in zip(X, cells) if value]


def page(*rows, header=False):
    cells = row(*kittitas.HEADER) if header else []
    text = list(HEADING) if header else []
    for fields in rows:
        cells.extend(fields)
        text.extend(value for _, value in fields)
    return kittitas._Page('\n'.join(text), tuple(cells))


def permit(number='BP-26-00001', work='COMMERCIAL - NEW', issued='09/03/2026',
           contractor='EXAMPLE CONSTRUCTION'):
    return row(number, work, '12 EXAMPLE ST', 'EXAMPLE OWNER', '9000.80', '350.50',
               contractor, '0123456', issued)


class KittitasCountyTests(unittest.TestCase):
    def test_discovery_matches_publisher_link_and_calendar_month(self):
        html = f'''
          <a href="{ARCHIVE_PATH}/2026//20260901.pdf">09/01/2026</a>
          <a href="{ARCHIVE_PATH}/2026//20261001.pdf">10/01/2026</a>
          <a href="{ARCHIVE_PATH}/2026//20261101.pdf">11/01/2026</a>
          <a href="{ARCHIVE_PATH}/2026//20261201.pdf">10/01/2026</a>
          <a href="https://other.example{ARCHIVE_PATH}/2026//20261001.pdf">10/01/2026</a>
        '''
        self.assertEqual(kittitas.discover(html, date(2026, 11, 28)), [OCTOBER, SEPTEMBER])

    def test_issue_scope_and_type_subtotals_continue_across_pages(self):
        p1 = page(permit(), row('1', '', '', '', '9000.80'),
                  permit('BP-26-00002', 'RESIDENTIAL - ADDITION'), header=True)
        p2 = page(permit('BP-26-00003', 'RESIDENTIAL - ALTERATION / REMODEL'),
                  row('2', '', '', '', '18001.60'),
                  permit('BP-26-00004', 'RESIDENTIAL - NEW'), row('1', '', '', '', '9000.80'))
        permits, observed, skipped = kittitas.parse([p1, p2], SEPTEMBER, 'digest')
        self.assertEqual([number for number, _ in observed], [f'BP-26-{number:05}' for number in range(1, 5)])
        self.assertEqual(skipped, 0)
        self.assertEqual(len(permits), 1)
        lead = classify_permit(permits[0])
        self.assertEqual((lead.status, lead.issued_date, lead.classification, lead.qualifies),
                         ('Issued', '2026-09-03', 'COMMERCIAL', True))
        self.assertEqual((lead.contractor, lead.owner, lead.address, lead.valuation),
                         ('EXAMPLE CONSTRUCTION', 'EXAMPLE OWNER', '12 EXAMPLE ST', 9000.80))
        self.assertEqual(lead.raw['source_permit_type'], 'COMMERCIAL - NEW')
        self.assertEqual(lead.raw['parcel_number'], '0123456')
        self.assertEqual(lead.source_url, SEPTEMBER.url + '#page=1')

    def test_owner_label_is_not_used_as_contractor_name(self):
        p = page(permit(contractor='OWNER'), row('1', '', '', '', '9000.80'), header=True)
        leads, _, _ = kittitas.parse([p], SEPTEMBER, 'digest')
        self.assertIsNone(leads[0].contractor)
        self.assertEqual(leads[0].owner, 'EXAMPLE OWNER')

    def test_unreconciled_group_or_invalid_issuance_fails(self):
        for rows, error in (
            ([permit(), row('2', '', '', '', '9000.80')], 'subtotal'),
            ([permit(), row('1', '', '', '', '9000.81')], 'subtotal'),
            ([permit(issued='10/02/2026'), row('1', '', '', '', '9000.80')], 'outside'),
            ([permit(), permit(), row('2', '', '', '', '18001.60')], 'duplicate'),
        ):
            with self.subTest(error=error):
                with self.assertRaisesRegex(ValueError, error):
                    kittitas.parse([page(*rows, header=True)], SEPTEMBER, 'digest')

    def test_independent_text_must_agree_with_dated_pdf_cells(self):
        p = page(permit(), row('1', '', '', '', '9000.80'), header=True)
        extra_id = kittitas._Page(p.text + '\nBP-26-00009', p.cells)
        with self.assertRaisesRegex(ValueError, 'IDs'):
            kittitas.parse([extra_id], SEPTEMBER, 'digest')


if __name__ == '__main__':
    unittest.main()
