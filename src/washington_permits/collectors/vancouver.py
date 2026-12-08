"""City of Vancouver's weekly issued workbooks, scoped to new commercial buildings."""

from datetime import date, datetime, timedelta
from hashlib import sha256
from io import BytesIO
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile
from zoneinfo import ZoneInfo

import requests

from ..models import Permit
from .base import CollectionResult
from .issued_reports import ReportLink, _download, latest_reports, report_anchors


INDEX = 'https://www.cityofvancouver.us/government/community-development/fees-reports-and-publications/'
SOURCE = 'City of Vancouver weekly issued building permit workbook'
SHEET = 'Building Permits Processed for'
XML = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
MAX_PART_BYTES = 4_000_000
MAX_RECORDS = 2_000
REPORT_FILE = re.compile(r'/wp-content/uploads/\d{4}/\d{2}/(\d{4}-\d{2}-\d{2})\.xlsx')
ID = re.compile(r'[A-Z]{3}-\d{6}')
EPOCH = date(1899, 12, 30)
FIELDS = {
    'APP TYPE', 'Group', 'Work Type', 'Calc. Valuation', 'Issued Date', 'APP #',
    'PROJNAME', 'SITE ADDRESS', 'Project Description', 'Milestone', 'Contractor Name', 'OCCUPANCYTYPE',
}


def discover(html, today):
    found = []
    for label, url, target in report_anchors(html, INDEX):
        match = REPORT_FILE.fullmatch(target.path)
        if not match or target.query:
            continue
        week = date.fromisoformat(match[1])
        if label not in {week.strftime('%m/%d/%Y'), f'{week.month}/{week.day}/{week.year}'}:
            continue
        if week.weekday() != 0 or week > today:
            continue
        found.append(ReportLink(week, week + timedelta(days=6), url))
    reports = latest_reports(found, 2)
    if len(reports) != 2:
        raise ValueError('Vancouver index must expose two official issued workbook periods')
    return reports


def _part(archive, name):
    if archive.getinfo(name).file_size > MAX_PART_BYTES:
        raise ValueError('Vancouver workbook XML exceeds its size limit')
    return ET.fromstring(archive.read(name))


def _cell_value(cell, strings):
    kind = cell.get('t')
    if kind == 'inlineStr':
        return ''.join(item.text or '' for item in cell.iter(XML + 't'))
    value = cell.findtext(XML + 'v', '').strip()
    if kind != 's':
        return value
    if not value.isdecimal() or int(value) >= len(strings):
        raise ValueError('Vancouver worksheet has an invalid shared string')
    return strings[int(value)]


def _workbook_rows(content):
    with ZipFile(BytesIO(content)) as archive:
        workbook = _part(archive, 'xl/workbook.xml')
        sheets = workbook.findall(f'{XML}sheets/{XML}sheet')
        if [sheet.get('name', '').strip() for sheet in sheets] != [SHEET]:
            raise ValueError('Vancouver report worksheet changed')
        props = workbook.find(XML + 'workbookPr')
        if props is not None and props.get('date1904') in {'true', '1'}:
            raise ValueError('Vancouver report date system changed')
        shared = (_part(archive, 'xl/sharedStrings.xml')
                  if 'xl/sharedStrings.xml' in archive.namelist() else ())
        strings = [''.join(text.text or '' for text in item.iter(XML + 't')) for item in shared]
        worksheet = _part(archive, 'xl/worksheets/sheet1.xml')
        table = _part(archive, 'xl/tables/table1.xml')
    table_range = re.fullmatch(r'A1:[A-Z]{1,3}(\d+)', table.get('ref', ''))
    rows = worksheet.findall(f'{XML}sheetData/{XML}row')
    table_rows = int(table_range[1]) if table_range else 0
    # Excel can retain formatting-only rows after the declared table boundary.
    if (not 2 <= table_rows <= MAX_RECORDS + 1 or len(rows) < table_rows
            or any(len(row) for row in rows[table_rows:])):
        raise ValueError('Vancouver worksheet rows do not match the published permit table')
    headers = {}
    for row_number, row in enumerate(rows[:table_rows], 1):
        if row.get('r') != str(row_number):
            raise ValueError('Vancouver permit table rows are not contiguous')
        cells = {}
        for cell in row.findall(XML + 'c'):
            column = re.fullmatch(r'([A-Z]{1,3})' + str(row_number), cell.get('r', ''))
            if not column or column[1] in cells:
                raise ValueError('Vancouver permit table has an invalid cell identity')
            cells[column[1]] = _cell_value(cell, strings).strip()
        if row_number == 1:
            headers = {value: column for column, value in cells.items() if value}
            if not FIELDS <= headers.keys() or len(headers) != sum(bool(value) for value in cells.values()):
                raise ValueError('Vancouver issued workbook columns changed')
            continue
        yield row_number, {field: cells.get(headers[field], '') for field in FIELDS}


def _date(value):
    if len(value) == 10 and value[4] == '-' and value[7] == '-':
        return date.fromisoformat(value)
    if not re.fullmatch(r'\d{5}(?:\.0+)?', value):
        raise ValueError('Vancouver permit has no explicit workbook issue date')
    return EPOCH + timedelta(days=int(value.split('.')[0]))


def parse_report(content, report, today):
    observed = {}
    permits = []
    digest = sha256(content).hexdigest()
    for row_number, row in _workbook_rows(content):
        number = row['APP #']
        issued = _date(row['Issued Date'])
        if not ID.fullmatch(number) or number in observed or not report.start <= issued <= min(report.end, today):
            raise ValueError('Vancouver workbook has conflicting permit identities or issue dates')
        observed[number] = issued.isoformat()
        if (row['APP TYPE'], row['Group'], row['Work Type']) != ('CMI', 'Commercial/Industrial', 'NEWBLDG'):
            continue
        if row['Milestone'] not in {'Inspections', 'Closed'} or not row['SITE ADDRESS'] or not row['Project Description']:
            continue
        valuation = row['Calc. Valuation']
        valuation = float(valuation) if re.fullmatch(r'\d{1,12}(?:\.\d+)?', valuation) else None
        permits.append(Permit(
            state='WA', jurisdiction='Vancouver', permit_number=number, issued_date=issued.isoformat(),
            permit_type='Commercial / New', building_use='Commercial',
            project_name=row['PROJNAME'] or 'New commercial building', address=row['SITE ADDRESS'],
            valuation=valuation or None, contractor=row['Contractor Name'] or None, status='Issued',
            source_name=SOURCE, source_url=report.url,
            raw={
                'permitclass': 'Commercial', 'permittypedesc': 'New',
                'source_work_type': row['Work Type'], 'source_milestone': row['Milestone'],
                'source_occupancy_type': row['OCCUPANCYTYPE'], 'source_description': row['Project Description'],
                'source_report_week': report.start.isoformat(), 'source_sheet': SHEET,
                'source_row': row_number, 'source_workbook_sha256': digest,
            },
        ))
    return permits, observed


class VancouverCollector:
    name = 'Vancouver'
    source_url = INDEX
    freshness_days = 14

    def collect(self, session=None, *, today=None):
        today = today or datetime.now(ZoneInfo('America/Los_Angeles')).date()
        if session is None:
            with requests.Session() as owned_session:
                owned_session.headers['User-Agent'] = 'WashingtonConstructionIntelligence/0.1 (public permit reports)'
                return self.collect(owned_session, today=today)
        reports = discover(_download(session, INDEX, 1_500_000).decode('utf-8-sig'), today)
        observations = {}
        permits = []
        for report in reports:
            rows, observed = parse_report(_download(session, report.url, 2_000_000), report, today)
            if observations.keys() & observed.keys():
                raise ValueError('Vancouver weekly workbooks repeat a permit ID')
            observations.update(observed)
            permits.extend(rows)
        latest_qualified = max((permit.issued_date for permit in permits), default='none in the published window')
        return CollectionResult(
            self.name, permits, self.source_url,
            f'Two City-issued workbooks through {max(observations.values())} included {len(observations)} dated permit IDs. '
            f'Eligible new commercial buildings: {len(permits)}. Latest qualifying issue: {latest_qualified}. '
            'Scope is City-issued commercial buildings with explicit NEWBLDG work and an issued date; '
            'residential subtypes, shops and trade permits are excluded.',
            observed_count=len(observations), observed_dates=sorted(set(observations.values())),
        )
