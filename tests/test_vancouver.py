from datetime import date
from io import BytesIO
import sys
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from washington_permits.classify import classify_permit
from washington_permits.collectors.issued_reports import ReportLink
from washington_permits.collectors.vancouver import INDEX, SHEET, VancouverCollector, discover, parse_report


WEEK = date(2026, 11, 16)
END = date(2026, 11, 22)
URL = 'https://www.cityofvancouver.us/wp-content/uploads/2026/11/2026-11-16.xlsx'
CONTROL = ReportLink(WEEK, END, URL)
HEADERS = [
    'APP TYPE', 'Group', 'Work Type', 'Calc. Valuation', 'Issued Date', 'APP #',
    'PROJNAME', 'SITE ADDRESS', 'Project Description', 'Milestone', 'Contractor Name', 'OCCUPANCYTYPE',
]
RECORD = ['CMI', 'Commercial/Industrial', 'NEWBLDG', '596323.44', '46343', 'CMI-300001',
          'New Commercial Fixture', '100 SE Example St', 'New retail structure', 'Inspections',
          'Example Contractor LLC', 'COM1-3']
SCHEMA = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'


def workbook(rows, *, table_rows=None):
    sheet = ET.Element('worksheet', xmlns=SCHEMA)
    table_data = ET.SubElement(sheet, 'sheetData')
    for number, values in enumerate(rows, 1):
        row = ET.SubElement(table_data, 'row', r=str(number))
        for col, value in zip('ABCDEFGHIJKLMNOPQ', values, strict=False):
            cell = ET.SubElement(row, 'c', r=f'{col}{number}', t='inlineStr')
            ET.SubElement(ET.SubElement(cell, 'is'), 't').text = value
    content = BytesIO()
    with ZipFile(content, 'w') as archive:
        archive.writestr('xl/worksheets/sheet1.xml', ET.tostring(sheet))
        archive.writestr('xl/workbook.xml',
                         f'<workbook xmlns="{SCHEMA}"><sheets><sheet name="{SHEET}"/></sheets></workbook>')
        archive.writestr('xl/tables/table1.xml', f'<table xmlns="{SCHEMA}" ref="A1:L{table_rows or len(rows)}"/>')
    return content.getvalue()


class VancouverTests(unittest.TestCase):
    def test_discovery_ignores_other_dates_and_domains(self):
        current = URL.replace('11-16', '11-23')
        html = (f'<a href="{current}">11/23/2026</a><a href="{URL}">11/16/2026</a>'
                f'<a href="{current.replace("www.cityofvancouver.us", "example.invalid")}">11/23/2026</a>'
                f'<a href="{URL.replace("11-16", "11-30")}">11/30/2026</a>')
        result = discover(html, date(2026, 11, 29))
        self.assertEqual([(report.start, report.end, report.url) for report in result],
                         [(date(2026, 11, 23), date(2026, 11, 29), current), (WEEK, END, URL)])

    def test_reconciles_table_and_publishes_only_explicit_commercial(self):
        residence = ['RES', 'New Construction', *RECORD[2:5], 'RES-300002',
                     *RECORD[6:-1], 'MIDH']
        pending = [*RECORD[:5], 'CMI-300003', *RECORD[6:9], 'Issue Permit', *RECORD[10:]]
        remodel = [*RECORD[:2], 'TI', *RECORD[3:5], 'CMI-300004', *RECORD[6:]]
        rows, observed = parse_report(workbook([HEADERS, RECORD, residence, pending, remodel]), CONTROL, END)
        self.assertEqual(set(observed), {'CMI-300001', 'RES-300002', 'CMI-300003', 'CMI-300004'})
        self.assertEqual(len(rows), 1)
        accepted = classify_permit(rows[0])
        self.assertEqual((accepted.permit_number, accepted.issued_date, accepted.classification),
                         ('CMI-300001', '2026-11-17', 'COMMERCIAL'))
        self.assertTrue(accepted.qualifies)
        self.assertEqual(accepted.source_url, URL)
        self.assertEqual(accepted.raw['source_row'], 2)

    def test_rejects_duplicates_and_dates_outside_published_week(self):
        with self.assertRaisesRegex(ValueError, 'conflicting permit identities or issue dates'):
            parse_report(workbook([HEADERS, RECORD, RECORD]), CONTROL, END)
        outside = [*RECORD[:4], '2026-11-23', *RECORD[5:]]
        with self.assertRaisesRegex(ValueError, 'conflicting permit identities or issue dates'):
            parse_report(workbook([HEADERS, outside]), CONTROL, END)

    def test_accepts_formatting_only_tail_but_rejects_unaccounted_rows(self):
        permits, observed = parse_report(workbook([HEADERS, RECORD, []], table_rows=2), CONTROL, END)
        self.assertEqual(observed, {'CMI-300001': '2026-11-17'})
        self.assertEqual(permits[0].raw['source_row'], 2)
        with self.assertRaisesRegex(ValueError, 'rows do not match'):
            parse_report(workbook([HEADERS, RECORD, RECORD], table_rows=2), CONTROL, END)
        with self.assertRaisesRegex(ValueError, 'rows do not match'):
            parse_report(workbook([HEADERS, RECORD], table_rows=3), CONTROL, END)


def hosted_check():
    result = VancouverCollector().collect(today=date(2026, 11, 29))
    assert result.source_url == INDEX and result.observed_count == 355, result.note
    assert result.observed_dates[0] == '2026-11-16' and result.observed_dates[-1] == '2026-11-29'
    permits = {p.permit_number: classify_permit(p) for p in result.permits}
    assert set(permits) == {'CMI-390087', 'CMI-392123'}
    for key, issue_date, row in (('CMI-390087', '2026-11-17', 2), ('CMI-392123', '2026-11-19', 3)):
        permit = permits[key]
        assert permit.issued_date == issue_date and permit.qualifies and permit.classification == 'COMMERCIAL'
        assert permit.source_url == URL and permit.raw['source_row'] == row
        assert permit.raw['source_milestone'] == 'Inspections' and permit.contractor
        print(permit.permit_number, permit.issued_date, permit.raw['source_row'], permit.source_url)
    print(result.note)


def hosted_repair_check():
    results = [VancouverCollector().collect(today=date(2026, 12, 7)) for _ in range(2)]
    for result in results:
        assert result.source_url == INDEX and result.observed_count == 391, result.note
        assert result.observed_dates[0] == '2026-11-23' and result.observed_dates[-1] == '2026-12-06'
        assert len(result.permits) == 1, result.note
        permit = classify_permit(result.permits[0])
        assert (permit.permit_number, permit.issued_date, permit.classification, permit.qualifies) == (
            'CMI-382042', '2026-11-30', 'COMMERCIAL', True,
        )
        assert permit.raw['source_row'] == 4 and permit.raw['source_milestone'] == 'Inspections'
        assert permit.source_url == 'https://www.cityofvancouver.us/wp-content/uploads/2026/12/2026-11-30.xlsx'
        print(permit.permit_number, permit.issued_date, permit.raw['source_row'], permit.source_url)
        print(result.note)
    assert results[0].permits == results[1].permits
    assert results[0].observed_dates == results[1].observed_dates


if __name__ == '__main__':
    if sys.argv[1:] == ['--hosted-vancouver']:
        hosted_check()
    elif sys.argv[1:] == ['--hosted-vancouver-repair']:
        hosted_repair_check()
    else:
        unittest.main()
