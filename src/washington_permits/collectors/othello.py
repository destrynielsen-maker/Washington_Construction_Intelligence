"""Dated building permits from the City of Othello's public monthly reports."""

from __future__ import annotations

from calendar import monthrange
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from html.parser import HTMLParser
from io import BytesIO
import json
import re
from urllib.parse import quote
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

import requests

from ..models import Permit
from .base import CollectionResult
from .issued_reports import ReportLink, _download, latest_reports


HOST = 'https://www.othellowa.gov'
INDEX = HOST + '/building-permit-reports'
ROOT = 'Building-and-Planning/Building Permit Reports'
FOLDER_ID = '110963'
SOURCE_NAME = 'City of Othello Building Permit Reports'
USER_AGENT = 'WashingtonConstructionIntelligence/0.1 (public permit reports)'
WIDGET_CLASSES = {'evo_cloud_widget', 'evo_param_media_folder', 'evo_param_hide_root_folder'}
YEAR_FOLDER = re.compile(r'Building Permit Reports (20\d{2})')
FILE_NAME = re.compile(r'(20\d{2})[.-]?(0[1-9]|1[0-2])(?:\.pdf)?')
HEADER = ('PERMIT NUM', 'Primary Address', 'CONTRACTOR- BUSINESS', 'Work Description', 'SEL_SUBTYPE',
          'Sub Type', 'Total Valuation', 'Date Issued', 'Total Permit Fees')
PERMIT_ID = re.compile(r'\bBLD\d{4}-\d{4,}\b')
DATE = re.compile(r'\d{1,2}/\d{1,2}/20\d{2}')
AMOUNT = r'(?:-|(?:\d{1,12}|\d{1,3}(?:,\d{3}){1,3})(?:\.\d{2})?)'
DOLLARS = re.compile(rf'{AMOUNT}\$')
ACCOUNTING_COLUMNS = re.compile(
    rf'(?P<leading>.*?) {{2,}}\$ +(?P<valuation>{AMOUNT})(?: +|(?<=-))'
    rf'(?P<issued>{DATE.pattern}) {{2,}}\$ +(?P<fee>{AMOUNT})'
)
TOTAL = re.compile(r'Total\s+(\d+)')


class _ReportWidget(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == 'div' and WIDGET_CLASSES <= set((fields.get('class') or '').split()):
            self.ids.append(fields.get('data-evo_media_folder_id'))


def _folder_url(folder=''):
    return (f'{HOST}/evo_cloud_widget/media_folder/?media_folder_id={FOLDER_ID}'
            f'&current_folder={quote(folder, safe="")}&evo_param_hide_root_folder=true')


def _allowed_download(session, rules, url, limit):
    if not rules.can_fetch(USER_AGENT, url):
        raise ValueError('Othello publisher crawler rules disallow the public permit source')
    return _download(session, url, limit)


def _folder(session, rules, name=''):
    data = json.loads(_allowed_download(session, rules, _folder_url(name), 1_000_000))
    in_root = not name
    path = ROOT + '/' + name if name else ROOT
    if (not isinstance(data, dict) or data.get('root_media_folder') != ROOT or
            data.get('current_folder') != name or data.get('current_media_folder_path') != path or
            data.get('in_root_folder') is not in_root or not isinstance(data.get('media'), list) or
            type(data.get('number_of_items_in_folder')) is not int or
            data['number_of_items_in_folder'] != len(data['media'])):
        raise ValueError('Othello public report folder identity or item count did not reconcile')
    return data


def _year_reports(data, folder_name, year, today):
    reports = []
    periods = set()
    for item in data['media']:
        name = item['name']
        match = FILE_NAME.fullmatch(name)
        path = quote(f'{ROOT}/{folder_name}/{name}', safe='/')
        if not match or int(match[1]) != year or item.get('frontend_url') != f'{HOST}/media/{path}':
            raise ValueError('Othello monthly report name, year, or same-origin file URL did not match')
        month = int(match[2])
        if month in periods:
            raise ValueError('Othello report folder has multiple files for one month')
        periods.add(month)
        end = date(year, month, monthrange(year, month)[1])
        if today - timedelta(days=120) <= end <= today:
            reports.append(ReportLink(end.replace(day=1), end, item['frontend_url']))
    return reports


def _discover(session, rules, today):
    index = _ReportWidget()
    index.feed(_allowed_download(session, rules, INDEX, 500_000).decode('utf-8-sig'))
    if index.ids != [FOLDER_ID]:
        raise ValueError('Othello official index did not contain the verified public permit report widget')

    root = _folder(session, rules)
    if root['media'] or not isinstance(root.get('folders'), list):
        raise ValueError('Othello root report folder has an unexpected structure')
    folders = {}
    for entry in root['folders']:
        name = entry['name']
        match = YEAR_FOLDER.fullmatch(name)
        if match:
            year = int(match[1])
            if year in folders:
                raise ValueError('Othello root report folder has duplicate publication years')
            folders[year] = name
    reports = []
    for year in (today.year, today.year - 1):
        if year in folders:
            name = folders[year]
            reports.extend(_year_reports(_folder(session, rules, name), name, year, today))
        if len(reports) >= 2:
            return latest_reports(reports, 2)
    raise ValueError('Othello has fewer than two recent completed monthly reports')


def _parse(pages, report, digest):
    title = report.start.strftime('%B %Y Building Permit Report')
    if not pages or next((line.strip() for line in pages[0][0].splitlines() if line.strip()), '') != title:
        raise ValueError('Othello PDF month or report title did not match the city index')
    rows = {}
    permits = []
    printed_total = None
    verified_header = False
    plain_ids = Counter()
    for page_number, (layout, plain) in enumerate(pages, 1):
        plain_ids.update(PERMIT_ID.findall(plain))
        for line in layout.splitlines():
            line = line.strip()
            fields = re.split(r' {2,}', line)
            if line.startswith(HEADER[0]):
                if tuple(fields) != HEADER or printed_total is not None:
                    raise ValueError('Othello issued-report table header changed')
                verified_header = True
            if total := TOTAL.fullmatch(line):
                if printed_total is not None:
                    raise ValueError('Othello report has more than one final count')
                printed_total = int(total[1])
            if not PERMIT_ID.fullmatch(fields[0]):
                continue
            number = fields[0]
            if accounting := ACCOUNTING_COLUMNS.fullmatch(line):
                fields = re.split(r' {2,}', accounting['leading'])
                fields.extend((accounting['valuation'] + '$', accounting['issued'], accounting['fee'] + '$'))
            if (not verified_header or printed_total is not None or len(fields) < 7 or number in rows or
                    not all(DOLLARS.fullmatch(value) for value in (fields[-3], fields[-1])) or
                    not DATE.fullmatch(fields[-2])):
                raise ValueError('Othello permit row does not have a unique ID and verified issuance columns')
            issued = datetime.strptime(fields[-2], '%m/%d/%Y').date()
            if not report.start <= issued <= report.end:
                raise ValueError('Othello permit issue date falls outside the report month')
            rows[number] = issued.isoformat()
            if fields[-4] != 'RESI-SING-NEW':
                continue
            if (len(fields) != len(HEADER) or fields[-5] != 'Single Family Residence' or
                    not re.match(r'^\d+\s+\S', fields[1])):
                raise ValueError('Othello new single-family permit has an ambiguous address or source subtype')
            amount = fields[-3][:-1].replace(',', '')
            valuation = None if amount == '-' else float(Decimal(amount))
            permits.append(Permit(
                state='WA', jurisdiction='Othello', permit_number=number, issued_date=rows[number],
                permit_type='Single Family / New', building_use='Single Family', project_name='New single-family dwelling',
                address=fields[1], units=1, valuation=valuation, status='Issued', source_name=SOURCE_NAME,
                source_url=f'{report.url}#page={page_number}', raw={
                    'permitclass': 'Single Family', 'permittypedesc': 'New', 'source_permit_subtype': fields[-4],
                    'source_period_start': report.start.isoformat(), 'source_period_end': report.end.isoformat(),
                    'source_pdf_sha256': digest,
                },
            ))
    if not verified_header or printed_total != len(rows) or plain_ids != Counter(rows.keys()):
        raise ValueError('Othello permit IDs or printed report total did not reconcile')
    return permits, rows


class OthelloPermitCollector:
    name = 'Othello'
    source_url = INDEX
    freshness_days = 45

    def collect(self, session=None, *, today=None):
        today = today or datetime.now(ZoneInfo('America/Los_Angeles')).date()
        if session is None:
            with requests.Session() as owned:
                owned.headers['User-Agent'] = USER_AGENT
                return self.collect(owned, today=today)

        from pypdf import PdfReader

        rules = RobotFileParser(HOST + '/robots.txt')
        rules.parse(_download(session, rules.url, 65_536).decode('utf-8-sig').splitlines())
        reports = _discover(session, rules, today)
        observed = {}
        accepted = []
        for report in reports:
            data = _allowed_download(session, rules, report.url, 3_000_000)
            if not data.startswith(b'%PDF-'):
                raise ValueError('Othello issued-permit file is not a PDF')
            pdf = PdfReader(BytesIO(data))
            if not 1 <= len(pdf.pages) <= 10:
                raise ValueError('Othello issued-permit report page count is outside the verified bounds')
            pages = [(page.extract_text(extraction_mode='layout') or '', page.extract_text() or '')
                     for page in pdf.pages]
            permits, rows = _parse(pages, report, sha256(data).hexdigest())
            if observed.keys() & rows.keys():
                raise ValueError('Othello issued-permit ID repeats across monthly reports')
            observed.update(rows)
            accepted.extend(permits)
        note = (f'{len(reports)} city issued-permit reports through {reports[0].end}. '
                f'{len(observed)} dated permit IDs, with {len(accepted)} qualifying as explicit new primary '
                'single-family construction.')
        return CollectionResult(self.name, accepted, self.source_url, note,
                                observed_count=len(observed), observed_dates=sorted(set(observed.values())))
