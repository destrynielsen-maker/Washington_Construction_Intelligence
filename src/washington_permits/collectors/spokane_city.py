"""Building issuance from the City of Spokane's latest publicly posted weekly report."""

from datetime import date, datetime, timedelta
from hashlib import sha256
from io import BytesIO
import re
from zoneinfo import ZoneInfo

from pypdf import PdfReader

from ..models import Permit
from .base import CollectionResult, new_session
from .issued_reports import ReportLink, _download, latest_reports, report_anchors


INDEX = 'https://my.spokanecity.org/business/resources/'
REPORT_HOST = 'static.spokanecity.org'
REPORT_PATH = re.compile(r'/documents/business/statistics/daily-activity-report/(20\d{2})/daily-activity-report-(20\d{2}-\d{2}-\d{2})\.pdf')
SOURCE = 'City of Spokane Daily Activity Report'
DAY = r'\d{1,2}/\d{1,2}/20\d{2}'
PERMIT_ID = r'B\d{7}[A-Z]{4}'
DATE_PAIR = re.compile(rf'\bFrom:\s*({DAY})\s+To:\s*({DAY})\b')
ROW = re.compile(rf'^({PERMIT_ID})\s+({DAY})\s')
PLAIN_ROW = re.compile(rf'^({PERMIT_ID})\s*\n({DAY})\s*$', re.M)
FOOTER = re.compile(r'^\s*Page (\d+) of (\d+)\s*$')
STATUS = re.compile(r'^(Issued|Final Inspection Done|Final)\s{2,}')
HEADER = ('Permit', 'Issue Date', 'Owner Name', 'Brief Description', 'Contractor/Architect/Engineer', '# House')


def _date(value):
    return datetime.strptime(value, '%m/%d/%Y').date()


def discover(html, today):
    reports = []
    for label, url, target in report_anchors(html, INDEX, additional_hosts=(REPORT_HOST,)):
        path = REPORT_PATH.fullmatch(target.path)
        if target.hostname != REPORT_HOST or target.query or not path:
            continue
        try:
            end = datetime.strptime(label, '%B %d, %Y').date()
            filename_date = date.fromisoformat(path[2])
        except ValueError:
            continue
        if path[1] == str(end.year) and end <= today and (filename_date - end).days in (0, 1):
            reports.append(ReportLink(end - timedelta(days=7), end, url))
    return latest_reports(reports, 2)


def _columns(line):
    positions = [line.index(label) for label in HEADER]
    if positions != sorted(positions) or positions[0] != 0:
        raise ValueError('unexpected Spokane City report column order')
    # Layout extraction can shift aligned text by one character on some pages.
    return [max(0, col - 2) for col in positions]


def _category(permit_id, units, brief, detail):
    if permit_id.endswith('BLDR') and units == 1 and re.search(r'\bnew SFR\b', brief + ' ' + detail, re.I):
        return 'Single Family'
    if permit_id.endswith('BLDR') and units == 2 and re.search(r'\bnew\b.*\bduplex\b', brief, re.I):
        return 'Multifamily'
    if permit_id.endswith('BLDC') and units >= 2 and re.match(r'new\b', detail, re.I) and re.search(
            r'\b(?:apartment building|multifamily building|fourplex|senior living|independent senior)\b', detail, re.I):
        return 'Multifamily'
    if permit_id.endswith('BLDC') and units == 0 and re.match(
            r'new\s+(?:(?:[\d,]+\s+sq(?:uare)?\.?\s+(?:foot|feet)\s+)?building shell|retail shell|commercial building)\b', detail, re.I):
        return 'Commercial'
    return None


def _parse_building(start, issue_date, body, report, digest):
    permit_id, brief, units_text, issue_page = start
    if not units_text.isdecimal():
        raise ValueError(f'Spokane City building record {permit_id} lacks its printed housing count')
    units = int(units_text)
    details = [(page, columns, line) for page, columns, line in body if STATUS.match(line)]
    if len(details) != 1:
        raise ValueError(f'Spokane City building record {permit_id} lacks one identifiable status row')
    detail_page, columns, line = details[0]
    address = line[columns[2]:columns[3]].strip()
    description = line[columns[3]:columns[4]].strip()
    category = _category(permit_id, units, brief, description)
    if not category:
        return None
    amount = re.search(r'\$([\d,]+(?:\.\d{2})?)\s*$', line)
    if not re.match(r'^\d+\s+\S', address) or not amount:
        raise ValueError(f'Spokane City eligible record {permit_id} lacks a verified address or valuation')
    names = {'Multifamily': 'New multifamily building', 'Single Family': 'New detached single-family dwelling',
             'Commercial': 'New commercial building'}
    project = brief.split('**', 1)[0].strip() if category == 'Multifamily' else names[category]
    return Permit(state='WA', jurisdiction='City of Spokane', permit_number=permit_id, issued_date=issue_date,
                  permit_type=f'{category} / New', building_use=category, project_name=project or names[category],
                  address=address, units=units or None, valuation=float(amount[1].replace(',', '')), status='Issued',
                  source_name=SOURCE, source_url=f'{report.url}#page={issue_page}', raw={
                      'permitclass': category, 'permittypedesc': 'New', 'description': names[category],
                      'source_scope_text': description, 'source_status': STATUS.match(line)[1],
                      'source_page': issue_page, 'source_detail_page': detail_page,
                      'source_period_start': report.start.isoformat(),
                      'source_period_end': report.end.isoformat(), 'source_pdf_sha256': digest,
                  })


def parse_report(content, report):
    pages = PdfReader(BytesIO(content)).pages
    if not 1 <= len(pages) <= 100:
        raise ValueError('Spokane City PDF page count is out of bounds')
    digest = sha256(content).hexdigest()
    rows = {}
    plain_rows = []
    body = None
    for page_num, page in enumerate(pages, 1):
        layout = page.extract_text(extraction_mode='layout')
        lines = layout.splitlines()
        if page_num == 1:
            periods = DATE_PAIR.findall(layout)
            if ('City of Spokane' not in layout or 'Daily Activity Report' not in layout or len(periods) != 1
                    or tuple(map(_date, periods[0])) != (report.start, report.end)):
                raise ValueError('Spokane City report does not match the official publisher and linked week')
        header = [i for i, line in enumerate(lines) if all(label in line for label in HEADER)]
        footers = [FOOTER.fullmatch(line).groups() for line in lines if FOOTER.fullmatch(line)]
        if len(header) != 1 or footers != [(str(page_num), str(len(pages)))]:
            raise ValueError('Spokane City report page sequence or column header is incomplete')
        cols = _columns(lines[header[0]])
        plain_rows.extend(PLAIN_ROW.findall(page.extract_text()))
        for line in lines[header[0] + 1:]:
            if not line.strip() or FOOTER.fullmatch(line) or line.startswith(('Status ', 'Applicant ')):
                continue
            row = ROW.match(line)
            if row:
                number, issue = row.groups()
                issued = _date(issue)
                if number in rows or not report.start <= issued <= report.end:
                    raise ValueError('duplicate Spokane City permit or issue date outside the linked week')
                body = []
                unit_match = re.search(r'\b(\d+)\s*$', line[cols[5] - 5:])
                start = (number, line[cols[3]:cols[4]].strip(), unit_match[1] if unit_match else '', page_num)
                rows[number] = (issue, start, body)
            elif body is not None:
                body.append((page_num, cols, line))
    if not rows or plain_rows != [(number, value[0]) for number, value in rows.items()]:
        raise ValueError('Spokane City native permit IDs and dates do not reconcile between PDF extraction layouts')
    permits = []
    dates = []
    for number, (issue, start, body) in rows.items():
        issue_date = _date(issue).isoformat()
        dates.append(issue_date)
        if number.endswith(('BLDC', 'BLDR')):
            permit = _parse_building(start, issue_date, body, report, digest)
            if permit is not None:
                permits.append(permit)
    return permits, sorted(dates)


class SpokaneCityCollector:
    name = 'City of Spokane'
    source_url = INDEX
    freshness_days = 14

    def collect(self, session=None, *, today=None):
        today = today or datetime.now(ZoneInfo('America/Los_Angeles')).date()
        if session is None:
            with new_session() as official:
                return self.collect(official, today=today)
        reports = discover(_download(session, INDEX, 2_000_000).decode('utf-8-sig'), today)
        current = reports[0]
        permits, dates = parse_report(_download(session, current.url, 5_000_000), current)
        previous = reports[1].end if len(reports) > 1 else None
        history_note = f'The previous linked report ends {previous}. ' if previous else ''
        latest_issue = max((permit.issued_date for permit in permits), default=None)
        issue_note = (f'The latest qualifying issue date is {latest_issue}. ' if latest_issue
                      else 'The posted week has no qualifying issuances. ')
        return CollectionResult(self.name, permits, self.source_url,
                                f'Official issue dates for the latest posted week {current.start} to {current.end}. '
                                f'{issue_note}{history_note}The City archive posts intermittently and coverage is limited to released weeks. '
                                'Scope is explicit new detached homes, multifamily and commercial buildings. '
                                'The combined contractor, architect and engineer field is omitted because it does not identify role.',
                                observed_count=len(dates), observed_dates=dates)
