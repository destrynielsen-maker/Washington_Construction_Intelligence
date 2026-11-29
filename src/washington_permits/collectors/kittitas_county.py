"""Kittitas County's public register of issued building permits."""
from __future__ import annotations

from bisect import bisect_right
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
import re
from zoneinfo import ZoneInfo

from ..models import Permit
from .issued_reports import ReportLink, collect_reports, latest_reports, report_anchors


INDEX = 'https://www.co.kittitas.wa.us/cds/building/reports.aspx'
SOURCE_NAME = 'Kittitas County Monthly Building Permits Issued'
TITLE = 'KITTITAS COUNTY BUILDING PERMITS ISSUED'
HEADER = ('Permit Number', 'Permit Type Name', 'Permit Address', 'Owner Name', 'Valuation',
          'Fees', 'Contractor', 'Parcel #', 'Issue Date')
DATE = r'\d{1,2}/\d{1,2}/20\d{2}'
PERIOD = re.compile(rf'^\s*({DATE})\s*-\s*({DATE})\s*$', re.M)
PERMIT = re.compile(r'\bBP-\d{2}-\d{5}\b')
REPORT_PATH = re.compile(r'/uploads/cds/building/permit-reports/(20\d{2})/{1,2}(20\d{6})\.pdf')
MONEY = re.compile(r'\d{1,12}(?:\.\d{0,2})?')
NEW_BUILDINGS = {'COMMERCIAL - NEW': 'Commercial'}
EXISTING_RESIDENTIAL = {'RESIDENTIAL - ADDITION', 'RESIDENTIAL - ALTERATION / REMODEL'}


@dataclass(frozen=True)
class _Page:
    text: str
    cells: tuple[tuple[float, str], ...]


def discover(html: str, today: date) -> list[ReportLink]:
    links = []
    for label, url, target in report_anchors(html, INDEX):
        path = REPORT_PATH.fullmatch(target.path)
        if not path or target.query or not re.fullmatch(DATE, label):
            continue
        try:
            start = datetime.strptime(label, '%m/%d/%Y').date()
        except ValueError:
            continue
        if start.day != 1 or path.groups() != (start.strftime('%Y'), start.strftime('%Y%m%d')):
            continue
        end = start.replace(day=monthrange(start.year, start.month)[1])
        if today - timedelta(days=120) <= end <= today:
            links.append(ReportLink(start, end, url))
    return latest_reports(links, 2)


def extract_pages(pages):
    extracted = []
    for page in pages:
        fonts = page['/Resources']['/Font'].get_object()
        if any(font.get_object().get('/Encoding') != '/WinAnsiEncoding' for font in fonts.values()):
            raise ValueError('unrecognized Kittitas report font encoding')
        coordinates = {}

        def visit(operator, operands, cm, tm):
            if operator not in {b'Tj', b'TJ'}:
                return
            chunks = operands[0] if operator == b'TJ' else operands
            text = ''.join(chunk.decode('cp1252') if isinstance(chunk, bytes) else chunk
                           for chunk in chunks if isinstance(chunk, (str, bytes)))
            x = round(cm[0] * tm[4] + cm[2] * tm[5] + cm[4], 1)
            y = round(cm[1] * tm[4] + cm[3] * tm[5] + cm[5], 1)
            coordinates.setdefault((x, y), []).append(text)

        text = page.extract_text(visitor_operand_before=visit) or ''
        cells = tuple((x, ' '.join(''.join(parts).split())) for (x, _), parts in coordinates.items())
        extracted.append(_Page(text, cells))
    return extracted


def _columns(page):
    labels = {label: x for x, label in page.cells if label in HEADER}
    if 'Permit Number' not in labels:
        split = [(x, label) for x, label in page.cells if label in {'Permit', 'Number'}]
        if [label for _, label in split] == ['Permit', 'Number'] and split[0][0] == split[1][0]:
            labels['Permit Number'] = split[0][0]
    if labels.keys() != set(HEADER):
        raise ValueError('unrecognized Kittitas issued building report schema')
    starts = [labels[label] for label in HEADER]
    if any(right - left < 25 for left, right in zip(starts, starts[1:])):
        raise ValueError('unrecognized Kittitas report column order')
    return [start - 2 for start in starts[1:]]


def _blocks(pages, breaks):
    for number, page in enumerate(pages, 1):
        fields = None
        for x, text in page.cells:
            if not text or text == TITLE:
                continue
            column = bisect_right(breaks, x)
            if column == 0 and (PERMIT.fullmatch(text) or text.isdecimal()):
                if fields is not None:
                    yield number, [' '.join(parts) for parts in fields]
                fields = [[text]] + [[] for _ in HEADER[1:]]
            elif fields is not None:
                fields[column].append(text)
        if fields is not None:
            yield number, [' '.join(parts) for parts in fields]


def parse(pages: list[_Page], report: ReportLink, digest: str):
    first = pages[0].text
    span = PERIOD.search(first)
    if (TITLE not in ' '.join(first.split()) or not span
            or tuple(datetime.strptime(value, '%m/%d/%Y').date() for value in span.groups()) !=
            (report.start, report.end)):
        raise ValueError('Kittitas issued building report does not match its linked month or publisher')

    plain_ids = PERMIT.findall('\n'.join(page.text for page in pages))
    observed = {}
    permits = []
    group = None
    group_count = 0
    group_value = Decimal(0)
    for page_number, fields in _blocks(pages, _columns(pages[0])):
        number, work, address, owner, valuation, _, contractor, parcel, issue_date = fields
        if number.isdecimal():
            if (int(number) != group_count or not group_count or issue_date
                    or group in NEW_BUILDINGS and (not MONEY.fullmatch(valuation) or Decimal(valuation) != group_value)):
                raise ValueError('Kittitas permit type subtotal does not reconcile')
            group, group_count, group_value = None, 0, Decimal(0)
            continue

        if number in observed or not re.fullmatch(DATE, issue_date):
            raise ValueError('duplicate Kittitas permit ID or missing explicit issue date')
        issued = datetime.strptime(issue_date, '%m/%d/%Y').date()
        if not report.start <= issued <= report.end:
            raise ValueError('Kittitas issue date is outside the linked report period')
        # The September register groups residential additions and remodels under one subtotal.
        work_group = 'RESIDENTIAL EXISTING' if work in EXISTING_RESIDENTIAL else work
        if not work or group is not None and group != work_group:
            raise ValueError('Kittitas permit rows do not match their reported type group')
        group = work_group
        group_count += 1
        observed[number] = issued.isoformat()

        category = NEW_BUILDINGS.get(work)
        if not category:
            continue
        if not MONEY.fullmatch(valuation) or not re.match(r'^\d+\s+\S', address) or not parcel.isdecimal():
            raise ValueError('Kittitas eligible permit lacks a verified valuation, address or parcel')
        group_value += Decimal(valuation)
        contractor = contractor if contractor.upper() not in {'', 'N/A', 'UNKNOWN', 'OWNER', 'OWNER BUILDER', 'OWNER-BUILDER'} else None
        permits.append(Permit(state='WA', jurisdiction='Kittitas County', permit_number=number,
            issued_date=issued.isoformat(), permit_type=f'{category} / New', building_use=category,
            project_name='New commercial building', status='Issued', valuation=float(Decimal(valuation)),
            address=address, contractor=contractor, owner=owner or None, source_name=SOURCE_NAME,
            source_url=f'{report.url}#page={page_number}', raw={
                'permitclass': category, 'permittypedesc': 'New', 'source_permit_type': work, 'parcel_number': parcel,
                'source_period_start': report.start.isoformat(), 'source_period_end': report.end.isoformat(),
                'source_pdf_sha256': digest,
            }))

    if group_count or not observed or len(plain_ids) != len(observed) or set(plain_ids) != observed.keys():
        raise ValueError('Kittitas permit IDs or end-of-report subtotals do not reconcile')
    return permits, list(observed.items()), 0


class KittitasCountyPermitCollector:
    name = 'Kittitas County'
    source_url = INDEX
    freshness_days = 45
    max_pdf_bytes = 5_000_000
    max_pages = 25
    scope_note = ('County-issued building permits. Commercial new builds qualify. Residential new rows '
                  'count toward issuance coverage while the report leaves the dwelling subtype unspecified.')
    discover = staticmethod(discover)
    extract_pages = staticmethod(extract_pages)
    parse = staticmethod(parse)

    def collect(self, session=None):
        today = datetime.now(ZoneInfo('America/Los_Angeles')).date()
        return collect_reports(self, session, today)
