"""New building permits from unincorporated Benton County's issued reports."""
from __future__ import annotations

from calendar import month_name, monthrange
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
import re
from urllib.parse import quote, unquote, urljoin, urlsplit
from zoneinfo import ZoneInfo

import requests

from ..models import Permit
from .issued_reports import ReportLink, _download, collect_reports, latest_reports, report_anchors


ROOT = 'https://www.bentoncountywa.gov/'
ARCHIVE_PATH = '/departments/community_development/building_division/monthly_activity_reports/'
INDEX = ROOT.rstrip('/') + ARCHIVE_PATH + 'index.php'
SOURCE_NAME = 'Benton County Monthly Building Activity Report'
YEAR_PAGE = re.compile(re.escape(ARCHIVE_PATH) + r'building_reports_(20\d{2})\.php')
PDF_PATH = re.compile(r'/Documents/Departments/Community Development/Building Division/Monthly Activity Reports/'
                      r'Building Reports (20\d{2})/([A-Za-z0-9 _-]+)\.pdf', re.I)
MONTH_LABEL = re.compile(r'([A-Za-z]+) (20\d{2}) PDF')
MONTHS = {name.casefold(): month for month, name in enumerate(month_name) if month}
FIELDS = ('Date Issued', 'Permit #', 'Permit Type', 'Tax Parcel', 'Street Address', 'City', 'Zip',
          'Owner', 'Description of Work', 'Valuation', 'Contractor')
ISSUE = re.compile(r'\d{2}-\d{2}-\d{4}')
PERMIT_NUMBER = re.compile(r'(?:\d{4,7}|[A-Z]{2,6}-\d{4}-\d+)')
MALFORMED_SOB_ID = re.compile(r'MECR-\d{5}-\d+')
AMOUNT = re.compile(r'[\d,]+\.\d{2}')
# County legend separates SFD/NC from dwelling and commercial repair/addition.
NEW_TYPES = {'SFD': 'Single Family', 'NC': 'Commercial'}
PARTIAL_WORK = re.compile(r'\b(?:foundation(?: work)? only|footings? only|grading only|shell demolition)\b', re.I)
NO_CONTRACTOR = {'', 'n/a', 'none', 'owner', 'owner builder', 'owner-builder', 'self', 'unknown', 'tbd'}


class _ReportDownloads(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == 'a' and fields.get('aria-label') and fields.get('href'):
            self.links.append((fields['aria-label'], fields['href']))


def _annual_archive(html: str, today: date) -> str:
    latest_closed_month = today.replace(day=1) - timedelta(days=1)
    years = {}
    for label, url, target in report_anchors(html, ROOT):
        match = YEAR_PAGE.fullmatch(target.path)
        if match and not target.query and label == f'Building Reports {match[1]}' and int(match[1]) <= latest_closed_month.year:
            years[int(match[1])] = url
    if not years:
        raise ValueError('Benton County monthly activity index has no published report year')
    return years[max(years)]


def discover(html: str, today: date) -> list[ReportLink]:
    downloads = _ReportDownloads()
    downloads.feed(html)
    reports = []
    for label, href in downloads.links:
        title = MONTH_LABEL.fullmatch(label)
        asset = urlsplit(urljoin(ROOT, href))
        decoded_path = unquote(asset.path)
        path = PDF_PATH.fullmatch(decoded_path)
        if (not title or not path or asset.scheme != 'https' or asset.netloc != urlsplit(ROOT).netloc or asset.fragment
                or (asset.query and not re.fullmatch(r't=\d{14,17}', asset.query))
                or title[2] != path[1] or title[1].casefold() not in path[2].casefold()):
            continue
        month = MONTHS.get(title[1].casefold())
        if not month:
            continue
        year = int(title[2])
        start = date(year, month, 1)
        end = date(year, month, monthrange(year, month)[1])
        if today - timedelta(days=120) <= end <= today:
            query = f'?{asset.query}' if asset.query else ''
            reports.append(ReportLink(start, end, ROOT.rstrip('/') + quote(decoded_path, safe='/') + query))
    return latest_reports(reports, 2)


def extract_pages(pages):
    extracted = []
    for page in pages:
        fonts = page['/Resources']['/Font'].get_object()
        if any(font.get_object().get('/Encoding') != '/WinAnsiEncoding' for font in fonts.values()):
            raise ValueError('unrecognized Benton County report font encoding')
        cells = {}

        def visit(operator, operands, cm, tm):
            if operator not in {b'Tj', b'TJ'}:
                return
            chunks = operands[0] if operator == b'TJ' else operands
            text = ''.join(chunk.decode('cp1252') if isinstance(chunk, bytes) else chunk
                           for chunk in chunks if isinstance(chunk, (bytes, str)))
            x = round(cm[0] * tm[4] + cm[2] * tm[5] + cm[4], 1)
            y = round(cm[1] * tm[4] + cm[3] * tm[5] + cm[5], 1)
            cells.setdefault((x, y), []).append(text)

        page.extract_text(visitor_operand_before=visit)
        extracted.append([(x, ' '.join(''.join(parts).split())) for (x, _), parts in cells.items()])
    return extracted


def _columns(page):
    columns = {name: x for x, name in page if name in FIELDS}
    if columns.keys() != set(FIELDS) or any(columns[a] >= columns[b] for a, b in zip(FIELDS, FIELDS[1:])):
        raise ValueError('unrecognized Benton County issued building report columns')
    return columns


def _field(block, position):
    return ' '.join(text for x, text in block if text and abs(x - position) <= 2.1)


def _lead(block, columns, number, code, issued, page, report, digest):
    parcel, street, city, zip_code, owner, description, contractor = (
        _field(block, columns[name]) for name in ('Tax Parcel', 'Street Address', 'City', 'Zip',
                                                   'Owner', 'Description of Work', 'Contractor')
    )
    if PARTIAL_WORK.search(description):
        return None
    values = [text for x, text in block if columns['Description of Work'] + 3 < x < columns['Contractor'] - 3
              and AMOUNT.fullmatch(text)]
    if not (re.fullmatch(r'\d{15}', parcel) and re.match(r'^\d+\s+\S', street) and city
            and re.fullmatch(r'\d{5}', zip_code) and description) or len(values) > 1:
        raise ValueError('Benton County new building lacks recognizable report fields')
    if contractor.casefold() in NO_CONTRACTOR or contractor.casefold() == owner.casefold():
        contractor = None
    category = NEW_TYPES[code]
    return Permit(state='WA', jurisdiction='Benton County', permit_number=number, issued_date=issued.isoformat(),
                  permit_type=f'{category} / New', building_use=category, address=f'{street}, {city}, WA {zip_code}',
                  project_name=description, valuation=float(values[0].replace(',', '')) if values else None,
                  units=1 if code == 'SFD' else None, contractor=contractor, status='Issued',
                  source_name=SOURCE_NAME, source_url=f'{report.url}#page={page}', raw={
                      'permitclass': category, 'permittypedesc': 'New', 'source_permit_type': code,
                      'description': description, 'parcel_number': parcel, 'source_role': 'Contractor' if contractor else None,
                      'source_period_start': report.start.isoformat(), 'source_period_end': report.end.isoformat(),
                      'source_pdf_sha256': digest,
                  })


def parse(pages, report: ReportLink, digest: str):
    columns = _columns(pages[0])
    raw_ids, seen, permits, totals = set(), [], [], []
    skipped = 0
    for page_number, page in enumerate(pages, 1):
        markers = [(i, text) for i, (x, text) in enumerate(page) if abs(x - columns['Date Issued']) <= 2.1
                   and (ISSUE.fullmatch(text) or text in {'TOTAL', 'GRAND TOTAL'})]
        for order, (start, stamp) in enumerate(markers):
            end = markers[order + 1][0] if order + 1 < len(markers) else len(page)
            block = page[start + 1:end]
            if stamp == 'TOTAL':
                continue
            if stamp == 'GRAND TOTAL':
                count = _field(block, columns['Permit #'])
                if page_number != len(pages) or order != len(markers) - 1 or not count.isdecimal():
                    raise ValueError('incorrect Benton County grand-total control')
                totals.append(int(count))
                continue
            if (len(block) < 2 or abs(block[0][0] - columns['Permit #']) > 2.1
                    or abs(block[1][0] - columns['Permit Type']) > 2.1):
                raise ValueError('unrecognized Benton County permit ID or permit type column')
            number, code = re.sub(r'\s*-\s*', '-', block[0][1]), block[1][1]
            malformed_sob = code == 'SOB' and MALFORMED_SOB_ID.fullmatch(number)
            if ((not PERMIT_NUMBER.fullmatch(number) and not malformed_sob)
                    or not re.fullmatch(r'[A-Z]{2,12}', code) or number in raw_ids):
                raise ValueError('invalid or duplicate Benton County permit identity or type')
            raw_ids.add(number)
            issued = datetime.strptime(stamp, '%m-%d-%Y').date()
            if malformed_sob:
                # Reconcile the printed total without publishing an unverified permit identity.
                skipped += 1
                continue
            if not report.start <= issued <= report.end:
                if code in NEW_TYPES:
                    raise ValueError('Benton County new-building issue date is outside the linked month')
                skipped += 1
                continue
            seen.append((number, issued.isoformat()))
            if code in NEW_TYPES and (lead := _lead(block, columns, number, code, issued, page_number, report, digest)):
                permits.append(lead)
    if not raw_ids or totals != [len(raw_ids)]:
        raise ValueError('Benton County permit rows do not reconcile to the printed grand total')
    return permits, seen, skipped


@dataclass(frozen=True)
class BentonCountyPermitCollector:
    source_url: str = INDEX
    name = 'Benton County'
    freshness_days = 45
    max_pdf_bytes = 5_000_000
    max_pages = 25
    scope_note = ('Unincorporated Benton County issuer. County SFD and NC codes only for leads. '
                  'Mailing city does not determine the issuing jurisdiction.')
    discover = staticmethod(discover)
    extract_pages = staticmethod(extract_pages)
    parse = staticmethod(parse)

    def collect(self, session=None):
        if session is None:
            with requests.Session() as owned:
                owned.headers['User-Agent'] = 'WashingtonConstructionIntelligence/0.1 (public permit reports)'
                return self.collect(owned)
        today = datetime.now(ZoneInfo('America/Los_Angeles')).date()
        archive = _annual_archive(_download(session, INDEX, 1_500_000).decode('utf-8-sig'), today)
        result = collect_reports(replace(self, source_url=archive), session, today)
        return replace(result, source_url=INDEX)
