"""Issued single-family permits from Pasco's public eTRAKiT search export."""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta
import hashlib
from html.parser import HTMLParser
from io import StringIO
import re
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

import requests

from ..models import Permit
from .base import CollectionResult


SOURCE = 'https://pas.csqrcloud.com/community-etrakit/Search/permit.aspx'
ROBOTS = 'https://pas.csqrcloud.com/robots.txt'
SOURCE_NAME = 'City of Pasco Public Issued Permit Search'
USER_AGENT = 'WashingtonConstructionIntelligence/0.1 (public permit reports)'
SEARCH = 'ctl00$cplMain$btnSearch'
EXPORT = 'ctl00$cplMain$btnExportToExcel'
SEARCH_BY = 'Permit_Main.ISSUED'
SEARCH_OP = 'AT LEAST'
COUNT = re.compile(r'Your search returned (\d{1,6}) total record\(s\)\.')
COLUMNS = (
    'PERMIT_NO', 'SITE_ADDR', 'STATUS', 'CONTRACTOR_NAME', 'PERMITTYPE', 'PERMITSUBTYPE', 'SITE_APN',
    'OWNER_NAME', 'APPLICANT_NAME', 'ISSUED', 'JOBVALUE', 'DESCRIPTION', 'APPLIED', 'EXPIRED',
    'FINALED', 'RECORDID',
)
PERMIT_NUMBER = re.compile(r'[A-Z][A-Z0-9-]{2,39}')
SINGLE_FAMILY = {'SFDU', 'SINGLE FAMILY DWELLING UNIT'}
WINDOW_DAYS = 7
MAX_RECORDS = 350


class _SearchForm(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.in_form = False
        self.hidden = {}
        self.controls = set()
        self.options = set()
        self.visible = []
        self.row = None
        self.cell = None
        self.count_text = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form':
            self.in_form = (attrs.get('method', '').lower() == 'post'
                            and urljoin(SOURCE, attrs.get('action', '')) == SOURCE)
        if not self.in_form:
            return
        if tag == 'input' and (name := attrs.get('name')):
            if attrs.get('type') == 'hidden':
                self.hidden[name] = attrs.get('value', '')
            if name in {SEARCH, EXPORT} and f"__doPostBack('{name}','')" in attrs.get('onclick', ''):
                self.controls.add(name)
        if tag == 'option' and attrs.get('value') in {SEARCH_BY, SEARCH_OP}:
            self.options.add(attrs['value'])
        if tag == 'span' and attrs.get('id') == 'cplMain_lblMoreResults':
            self.count_text = []
        if tag == 'tr' and {'rgRow', 'rgAltRow'}.intersection(attrs.get('class', '').split()):
            self.row = []
        if tag == 'td' and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)
        if self.count_text is not None:
            self.count_text.append(data)

    def handle_endtag(self, tag):
        if tag == 'td' and self.cell is not None:
            self.row.append(' '.join(''.join(self.cell).split()))
            self.cell = None
        if tag == 'tr' and self.row is not None:
            if len(self.row) != len(COLUMNS):
                raise ValueError('unrecognized Pasco visible permit grid columns')
            self.visible.append(self.row[0])
            self.row = None
        if tag == 'span' and isinstance(self.count_text, list):
            self.total_label = ' '.join(''.join(self.count_text).split())
            self.count_text = None
        if tag == 'form':
            self.in_form = False

    def postback(self, control, start):
        if control not in self.controls or not self.hidden.get('__VIEWSTATE') or self.options != {SEARCH_BY, SEARCH_OP}:
            raise ValueError('unrecognized Pasco guest permit search form')
        return {**self.hidden, '__EVENTTARGET': control, '__EVENTARGUMENT': '',
                'ctl00$cplMain$ddSearchBy': SEARCH_BY, 'ctl00$cplMain$ddSearchOper': SEARCH_OP,
                'ctl00$cplMain$txtSearchString': start.strftime('%m/%d/%Y')}

    def total(self):
        match = COUNT.fullmatch(getattr(self, 'total_label', ''))
        if not match:
            raise ValueError('Pasco search did not publish a verifiable result total')
        total = int(match[1])
        if total > MAX_RECORDS or (total > 0) != bool(self.visible) or len(set(self.visible)) != len(self.visible):
            raise ValueError('Pasco visible result count or IDs failed validation')
        return total


def _request(session, url, method='GET', data=None, limit=2_500_000):
    with session.request(method, url, data=data, stream=True, allow_redirects=False,
                         timeout=(5, 22), headers={'User-Agent': USER_AGENT, 'Referer': SOURCE}) as response:
        if response.status_code != 200:
            return response.status_code, response.headers, b''
        content = bytearray()
        for chunk in response.iter_content(chunk_size=65_536):
            content.extend(chunk)
            if len(content) > limit:
                raise ValueError('Pasco public response exceeds its verified size bound')
        return response.status_code, response.headers, bytes(content)


def _check_policy(session):
    status, headers, body = _request(session, ROBOTS, limit=64_000)
    redirect = urlsplit(headers.get('Location', ''))
    # The vendor currently routes the robots resource to sign-in. Treat it as
    # unavailable and never follow that redirect or sign in for guest data.
    if status == 404 or (status == 302
                          and (redirect.scheme, redirect.netloc, redirect.path) ==
                          ('https', 'sso.csqrcloud.com', '/pas/connect/authorize')):
        return
    if status != 200 or '<html' in body[:1000].decode('utf-8-sig', errors='replace').lower():
        raise ValueError('Pasco public portal policy could not be verified')
    robots = RobotFileParser(ROBOTS)
    robots.parse(body.decode('utf-8-sig').splitlines())
    if not robots.can_fetch(USER_AGENT, SOURCE):
        raise ValueError('Pasco publisher policy disallows guest permit search')


def _get_form(session, data=None):
    status, headers, body = _request(session, SOURCE, 'POST' if data is not None else 'GET', data)
    if status != 200 or headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'text/html':
        raise ValueError(f'Pasco guest permit search did not return public HTML (HTTP {status})')
    return _SearchForm(body.decode('utf-8-sig'))


def _parse_export(data, search, start, end, expected):
    reader = csv.DictReader(StringIO(data.decode('utf-8-sig')))
    if tuple(reader.fieldnames or ()) != COLUMNS:
        raise ValueError('unrecognized Pasco issued permit CSV columns')

    permits = []
    observed = {}
    digest = hashlib.sha256(data).hexdigest()
    for row in reader:
        if None in row or any(value is None for value in row.values()):
            raise ValueError('incomplete Pasco issued permit CSV row')
        record = {field: value.strip() for field, value in row.items()}
        number = record['PERMIT_NO']
        if not PERMIT_NUMBER.fullmatch(number) or number in observed:
            raise ValueError('invalid or duplicate Pasco permit number')
        issue = datetime.strptime(record['ISSUED'], '%m/%d/%Y').date()
        if not start <= issue <= end:
            raise ValueError('Pasco issue date is outside the requested window')
        observed[number] = issue.isoformat()
        if (record['STATUS'] != 'ISSUED' or record['FINALED']
                or record['PERMITTYPE'] != 'RESIDENTIAL NEW CONSTRUCTION'
                or record['PERMITSUBTYPE'] not in SINGLE_FAMILY):
            continue

        value = record['JOBVALUE'].replace('$', '').replace(',', '')
        address = record['SITE_ADDR']
        if not re.match(r'^\d+\s+\S', address) or (value and not re.fullmatch(r'\d{1,12}(?:\.\d{1,2})?', value)):
            raise ValueError('eligible Pasco permit lacks a verified address or valuation')
        contractor = record['CONTRACTOR_NAME']
        if contractor.upper() in {'', 'OWNER', 'OWNER BUILDER', 'OWNER-BUILDER', 'N/A', 'UNKNOWN'}:
            contractor = None
        permits.append(Permit(state='WA', jurisdiction='Pasco', permit_number=number,
            issued_date=issue.isoformat(), permit_type='Single Family / New', building_use='Single Family',
            project_name='New single-family dwelling', address=address, units=1, status='Issued',
            valuation=float(value) if value else None, contractor=contractor, source_name=SOURCE_NAME,
            source_url=SOURCE, raw={
                'permitclass': 'Single Family', 'permittypedesc': 'New', 'source_status': record['STATUS'],
                'source_permit_type': record['PERMITTYPE'], 'source_permit_subtype': record['PERMITSUBTYPE'],
                'parcel_number': record['SITE_APN'] or None, 'source_csv_sha256': digest,
            }))
    if len(observed) != expected or not set(search.visible) <= observed.keys():
        raise ValueError('Pasco full CSV and visible search total do not reconcile')
    return permits, sorted(set(observed.values()))


class PascoPermitCollector:
    name = 'Pasco'
    source_url = SOURCE
    freshness_days = 14

    def collect(self, session=None, *, today=None):
        today = today or datetime.now(ZoneInfo('America/Los_Angeles')).date()
        if session is None:
            with requests.Session() as guest:
                return self.collect(guest, today=today)
        start = today - timedelta(days=WINDOW_DAYS - 1)
        _check_policy(session)
        work = _get_form(session)
        result = _get_form(session, work.postback(SEARCH, start))
        expected = result.total()
        permits, dated = [], []
        if expected:
            status, headers, data = _request(session, SOURCE, 'POST', result.postback(EXPORT, start))
            if status != 200 or headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'text/csv':
                raise ValueError(f'Pasco guest export did not return public CSV (HTTP {status})')
            permits, dated = _parse_export(data, result, start, today, expected)
        return CollectionResult(self.name, permits, SOURCE,
            f'City public export for {start} through {today}. {expected} dated permit IDs; '
            f'{len(permits)} issued primary single-family permits qualify.',
            observed_count=expected, observed_dates=dated)
