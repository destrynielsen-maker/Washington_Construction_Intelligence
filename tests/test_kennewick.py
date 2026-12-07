from datetime import date
import unittest
from unittest.mock import MagicMock, patch

from washington_permits.classify import classify_permit
from washington_permits.collectors.kennewick import KennewickCollector, parse_report
from washington_permits.pipeline import _success


WIDTHS = [13,16,52,27,38,43]


def columns(*cells):
    return ''.join(f'{c:<{w}}' for c,w in zip(cells,WIDTHS)) + cells[-1]


HEADER = columns('Issue Date','Number','Type / Work Class','Address','Owner','Contractor','Valuation')
FIRST = columns('11/18/2026','BLDR-2026-0001','Residential / Express Detached Single Family',
                '100 EXAMPLE AVE','FICTIONAL OWNER','FICTIONAL CONTRACTING','$352,726.00')
WRAP = columns('','','Dwelling','','','LLC','')
ROOF = columns('11/20/2026','BLDR-2026-0002','Residential / Reroof',
               '102 EXAMPLE AVE','OTHER OWNER','EXAMPLE ROOFER','$12.00')
SELF = columns('11/19/2026','BLDR-2026-0003','Residential / Detached Single Family Dwelling',
               '104 EXAMPLE AVE','SAME NAME','same name','$1.00')


def report(*rows, footer='1 of 1', period='11/16/2026 - 11/22/2026'):
    return '\n'.join(('Permit Activity Report',period,HEADER,*rows,footer))+'\f'


def parse(layout):
    return parse_report(layout,today=date(2026,11,26),digest='evidence')


class KennewickTests(unittest.TestCase):
    def test_split_work_class_roles_filtering_and_duplicate(self):
        result = parse(report(FIRST, WRAP, ROOF, FIRST, WRAP, SELF))
        self.assertEqual(result.observed_count, 4)
        self.assertEqual(len(result.permits), 2)
        found = classify_permit(result.permits[0])
        self.assertEqual(found.classification,'SINGLE_FAMILY')
        self.assertEqual(found.issued_date,'2026-11-18')
        self.assertEqual(found.contractor,'FICTIONAL CONTRACTING LLC')
        self.assertEqual(found.raw['source_role'],'Contractor')
        self.assertEqual(found.raw['source_period_end'],'2026-11-22')
        self.assertEqual(found.raw['source_pdf_sha256'],'evidence')
        self.assertIsNone(found.owner)
        self.assertNotIn('FICTIONAL OWNER',str(found.to_dict()))
        self.assertIsNone(result.permits[1].contractor)

    def test_no_eligible_projects_does_not_hide_observed_source_freshness(self):
        result = parse(report(ROOF))
        status = _success(result,0,None,'2026-11-26',date(2026,11,26),14)
        self.assertEqual(status['status'],'healthy')
        self.assertEqual(status['records_seen'],1)
        self.assertEqual(status['newest_permit_date'],'2026-11-20')
        self.assertEqual(status['qualifying_records'],0)

    def test_final_title_and_footer_page_preserves_issued_rows(self):
        period = '11/23/2026 - 11/29/2026'
        issue = FIRST.replace('11/18/2026', '11/25/2026')
        trailer = f'  Permit Activity Report\n\n  {period}\n\n  2 of 2\n\f'
        result = parse_report(report(issue, WRAP, footer='1 of 2', period=period) + trailer,
                              today=date(2026, 12, 1), digest='evidence')
        self.assertEqual(result.observed_count, 1)
        self.assertEqual(result.observed_dates, ['2026-11-25'])
        self.assertEqual([permit.permit_number for permit in result.permits], ['BLDR-2026-0001'])
        self.assertEqual(result.permits[0].raw['source_page'], 1)

    def test_rejects_unrecognized_content_or_sequence_on_headerless_pages(self):
        first = report(FIRST, WRAP, footer='1 of 2')
        trailer = 'Permit Activity Report\n11/16/2026 - 11/22/2026\n2 of 2\n\f'
        invalid_layouts = {
            'heading drift': first + trailer.replace('2 of 2', 'Permit Number\n2 of 2'),
            'row data without header': first + trailer.replace('2 of 2', f'{ROOF}\n2 of 2'),
            'mismatched period': first + trailer.replace('11/22/2026', '11/23/2026'),
            'mismatched footer': first + trailer.replace('2 of 2', '1 of 2'),
            'first page without a header': trailer.replace('2 of 2', '1 of 2') + report(FIRST, WRAP, footer='2 of 2'),
            'interior page without a header': first.replace('1 of 2', '1 of 3') + trailer.replace('2 of 2', '2 of 3')
                                              + report(ROOF, footer='3 of 3'),
            'zero report rows': report(footer='1 of 2') + trailer,
        }
        for label, malformed in invalid_layouts.items():
            with self.subTest(label=label), self.assertRaises(ValueError):
                parse(malformed)

    def test_rejects_schema_page_drift_and_date_errors(self):
        for malformed in [report(FIRST,WRAP,footer='1 of 2'), report(FIRST,WRAP).replace('Contractor','Applicant'),
                          report(FIRST,WRAP).replace('11/18/2026','11/28/2026'), report(FIRST,WRAP).replace('11/22/2026','11/30/2026')]:
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                parse(malformed)

    def test_conflicting_duplicates_fail_closed(self):
        with self.assertRaisesRegex(ValueError,'conflicting duplicate'):
            parse(report(FIRST,WRAP,FIRST.replace('100 EXAMPLE','102 EXAMPLE'),WRAP))

    def test_collector_uses_per_page_layout_and_preserves_page_evidence(self):
        session = MagicMock()
        response = session.get.return_value.__enter__.return_value
        response.url = KennewickCollector.source_url
        response.iter_content.return_value = [b'%PDF-test']
        pages = [MagicMock(), MagicMock()]
        pages[0].extract_text.return_value = report(FIRST, WRAP, footer='1 of 2').rstrip('\f')
        pages[1].extract_text.return_value = report(ROOF, footer='2 of 2').rstrip('\f')

        with patch('washington_permits.collectors.kennewick.PdfReader', return_value=MagicMock(pages=pages)):
            result = KennewickCollector().collect(session)

        self.assertEqual(result.observed_count, 2)
        self.assertEqual([permit.permit_number for permit in result.permits], ['BLDR-2026-0001'])
        self.assertEqual(result.permits[0].raw['source_page'], 1)
        for page in pages:
            page.extract_text.assert_called_once_with(extraction_mode='layout')

    def test_bot_wall_is_not_empty_report(self):
        session = MagicMock()
        response = session.get.return_value.__enter__.return_value
        response.iter_content.return_value = [b'<html>Forbidden</html>']
        with self.assertRaisesRegex(ValueError,'did not return a PDF'):
            KennewickCollector().collect(session)
