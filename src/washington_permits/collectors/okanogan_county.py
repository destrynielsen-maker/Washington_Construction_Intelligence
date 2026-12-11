"""Primary single-family dwellings from Okanogan County's weekly issued reports."""

from calendar import month_name
from datetime import date, datetime, timedelta
from hashlib import sha256
from io import BytesIO
import re
from time import sleep
from zoneinfo import ZoneInfo

import requests

from ..models import Permit
from .base import CollectionResult
from .issued_reports import _download, report_anchors


INDEX = 'https://www.okanogancounty.gov/374/Monthly-Reports'
SOURCE = 'Okanogan County Weekly Building Permits Issued'
ARCHIVE_WEEK = re.compile(r'(?P<month>0[1-9]|1[0-2])(?P<year>20\d{2}) WEEK (?P<week>[1-5]) WEB Report', re.I)
TITLE = re.compile(r'Okanogan County Building Permits Issued for (?:the )?WEEK ([1-5]) of ([A-Za-z]+) (.+)', re.I)
SHORT_PERIOD = re.compile(r'(\d{1,2})\s*[-–]\s*(\d{1,2}), (20\d{2})')
FULL_DAY = r'\d{1,2}/\d{1,2}/20\d{2}'
FULL_PERIOD = re.compile(rf'({FULL_DAY})\s*(?:TO|[-–])\s*({FULL_DAY})', re.I)
HEADING = 'Date1 Area City Permit # Building Type Replace Parcel # Permit Fee Plan Check Valuation SQ FT'
FOOTER = re.compile(r'Page (\d+) of (\d+)\s*Okanogan County Building Dept\b', re.I)
ROW = re.compile(r'(?P<issued>\d{1,2}/\d{1,2}/20\d{2}) (?P<area>[A-Z]+) (?P<city>.+?) '
                 r'(?P<number>\d{2}-\d{4}) (?P<details>\S.*)')
MONEY = r'\$[\d,]+\.\d{2}'
DWELLING = re.compile(rf'(?P<typ>STICK FRAME|SF) (?P<parcel>\d{{10}}) {MONEY} {MONEY} '
                      r'(?P<valuation>\$[\d,]+\.\d{2}) (?P<sqft>[\d,]+)')


def discover(html, today):
    recent = today - timedelta(days=95)
    reports = {}
    for label, url, target in report_anchors(html, INDEX):
        match = ARCHIVE_WEEK.fullmatch(label)
        if not match or target.query:
            continue
        slug = re.escape(label.replace(' ', '-'))
        if not re.fullmatch(rf'/DocumentCenter/View/\d+/{slug}', target.path, re.I):
            continue
        month = date(int(match['year']), int(match['month']), 1)
        if recent <= month <= today:
            reports.setdefault((month, int(match['week'])), set()).add(url)
    selected = sorted(reports, reverse=True)[:2]
    if not selected or any(len(reports[key]) != 1 for key in selected):
        raise ValueError('No unambiguous Okanogan weekly issued-permit links')
    return [(month, week, next(iter(reports[month, week]))) for month, week in selected]


def parse(pages, month, week, today, url, digest):
    first = [' '.join(line.split()) for line in pages[0].splitlines() if line.strip()]
    match = TITLE.fullmatch(' '.join(first[:2]))
    if not match or int(match[1]) != week or match[2].casefold() != month_name[month.month].casefold():
        raise ValueError('Unrecognized Okanogan County issued-report period')
    span = match[3]
    if short := SHORT_PERIOD.fullmatch(span):
        if int(short[3]) != month.year:
            raise ValueError('Unrecognized Okanogan County issued-report period')
        start, end = (month.replace(day=int(day)) for day in short.groups()[:2])
    elif full := FULL_PERIOD.fullmatch(span):
        start, end = (datetime.strptime(day, '%m/%d/%Y').date() for day in full.groups())
        if any(day.replace(day=1) != month for day in (start, end)):
            raise ValueError('Unrecognized Okanogan County issued-report period')
    else:
        raise ValueError('Unrecognized Okanogan County issued-report period')
    if not 0 <= (end - start).days <= 7 or end > today:
        raise ValueError('Okanogan weekly issue period is outside supported limits')

    permits, observed = [], {}
    category = None
    for page_number, page in enumerate(pages, 1):
        lines = [' '.join(line.split()) for line in page.splitlines() if line.strip()]
        if (lines.count(HEADING) != 1 or not (footer := FOOTER.match(lines[-1]))
                or (int(footer[1]), int(footer[2])) != (page_number, len(pages))):
            raise ValueError('Unrecognized Okanogan County report columns or page sequence')
        for line in lines[lines.index(HEADING) + 1:-1]:
            if re.fullmatch(r'[A-Z0-9 /&(),.-]+', line) and line[0].isalpha():
                category = line
                continue
            row = ROW.fullmatch(line)
            if not row or not category:
                raise ValueError('Unrecognized Okanogan County dated permit row')
            issued = datetime.strptime(row['issued'], '%m/%d/%Y').date()
            number = row['number']
            if number in observed or not start <= issued <= end:
                raise ValueError('Duplicate Okanogan permit ID or issue date outside the report')
            observed[number] = issued.isoformat()
            if category != 'SINGLE FAMILY DWELLING' or not (building := DWELLING.fullmatch(row['details'])):
                continue
            permits.append(Permit('WA', 'Okanogan County', number, issued.isoformat(),
                permit_type='Single Family / New', building_use='Single Family',
                project_name='New single-family dwelling', address=f"Parcel {building['parcel']} · {row['city'].title()}",
                valuation=float(building['valuation'][1:].replace(',', '')), status='Issued',
                source_name=SOURCE, source_url=f'{url}#page={page_number}',
                raw={'permitclass': 'Single Family', 'permittypedesc': 'New', 'source_status': 'Issued',
                     'source_period_start': start.isoformat(), 'source_period_end': end.isoformat(),
                     'source_page': page_number, 'source_pdf_sha256': digest, 'parcel_number': building['parcel'],
                     'reported_city': row['city'], 'source_type': building['typ'],
                     'square_feet': int(building['sqft'].replace(',', ''))}))
    if not observed:
        raise ValueError('Okanogan County weekly report contained no verified permits')
    return permits, observed, end


class OkanoganCountyPermitCollector:
    name = 'Okanogan County'
    source_url = INDEX
    freshness_days = 14
    crawl_delay = 10

    def collect(self, session=None, today=None):
        if session is None:
            with requests.Session() as owned:
                owned.headers['User-Agent'] = 'WashingtonConstructionIntelligence/0.1 (public permit reports)'
                return self.collect(owned, today)
        from pypdf import PdfReader

        today = today or datetime.now(ZoneInfo('America/Los_Angeles')).date()
        reports = discover(_download(session, INDEX, 1_500_000).decode('utf-8-sig'), today)
        permits, observed, periods = [], {}, []
        for month, week, url in reports:
            sleep(self.crawl_delay)
            pdf = _download(session, url, 3_000_000)
            if not pdf.startswith(b'%PDF-'):
                raise ValueError('Okanogan County weekly report did not return a PDF')
            reader = PdfReader(BytesIO(pdf))
            if not 1 <= len(reader.pages) <= 15:
                raise ValueError('Okanogan County weekly report page count is outside supported limits')
            rows, dates, end = parse([page.extract_text() or '' for page in reader.pages], month, week,
                                     today, url, sha256(pdf).hexdigest())
            if observed.keys() & dates.keys():
                raise ValueError('Duplicate Okanogan permit IDs across weekly reports')
            observed.update(dates)
            permits.extend(rows)
            periods.append(end)
        note = (f'{len(reports)} weekly reports through {max(periods)}. Dated permit IDs: {len(observed)}. '
                f'Eligible leads: {len(permits)}. County single-family dwelling records include parcel and locality.')
        return CollectionResult(self.name, permits, INDEX, note, observed_count=len(observed),
                                observed_dates=sorted(set(observed.values())))
