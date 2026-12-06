"""Collect explicit Bellevue primary single-family issuances from MyBuildingPermit."""

from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import re
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

from ..models import Permit
from .base import CollectionResult


SOURCE = 'https://permitsearch.mybuildingpermit.com/'
SEARCH = SOURCE + 'SearchPermits/GetSearchResults'
PERMIT_ID = re.compile(r'\d{2} \d{6} BS')
SOURCE_DATE = re.compile(r'/Date\((\d{13})\)/')
WINDOW_DAYS = 30
WINDOW_SLICE_DAYS = 15
MAX_WINDOW_ROWS = 250
ISSUANCE_STATUSES = {'issued', 'complete', 'completed', 'closed', 'finaled'}
PRIMARY_HOME = re.compile(
    r'\bnew(?: construction(?: of)?)?'
    r'(?: (?:a|an|detached|one|two|three|(?:one|two|three|\d+)[ -]story|story|[123])){0,5} '
    r'(?:sfr|single[ -]family (?:residence|dwelling|home|house)|(?:main|primary) house)\b',
    re.I,
)
OUTSIDE_SCOPE = re.compile(
    r'\b(?:adus?|dadus?|accessory dwelling|duplex(?:es)?|triplex(?:es)?|'
    r'townhouses?|townhomes?|middle housing|multi[ -]?family|common walls?|remodel(?:s|ed|ing)?|'
    r'alterations?|additions?|(?:reuse|preserv\w*|retain\w*) (?:the )?(?:existing )?(?:subfloor|foundation)|'
    r'(?:two|three|four|[2-9])(?: \([2-9]\))? (?:new )?(?:sfrs?|single[ -]family (?:homes?|residences?)))\b',
    re.I,
)


class SearchForm(HTMLParser):
    def __init__(self):
        super().__init__()
        self.token = None

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == 'input' and fields.get('name') == '__RequestVerificationToken':
            self.token = fields.get('value')


def _source_day(value):
    match = SOURCE_DATE.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError('Bellevue permit is missing an official issuance date')
    issued = datetime.fromtimestamp(int(match[1]) / 1000, timezone.utc)
    # MyBuildingPermit encodes Bellevue calendar dates at Pacific midnight.
    if issued.hour not in {7, 8} or issued.minute or issued.second or issued.microsecond:
        raise ValueError('Bellevue permit date is not an official local calendar date')
    return issued.date()


def _parse_issued(rows, start, end):
    if not isinstance(rows, list) or len(rows) >= MAX_WINDOW_ROWS:
        raise ValueError('Bellevue search did not return a complete bounded permit list')
    permits = []
    observed = {}
    required = {'Jurisdiction', 'PermitNumber', 'PermitType', 'IssuedDate',
                'PermitStatus', 'PermitDescription', 'Address'}
    for row in rows:
        if not isinstance(row, dict) or not required <= row.keys():
            raise ValueError('Bellevue public issued results changed their record format')
        number = row['PermitNumber']
        if (row['Jurisdiction'] != 'Bellevue' or row['PermitType'] != 'BS'
                or not isinstance(number, str) or not PERMIT_ID.fullmatch(number)
                or number in observed):
            raise ValueError('Bellevue search returned a conflicting issuer, type or permit ID')
        issued = _source_day(row['IssuedDate'])
        if not start <= issued <= end:
            raise ValueError('Bellevue issue date falls outside the public query')
        observed[number] = issued.isoformat()
        status = row['PermitStatus'] or ''
        scope = ' '.join((row['PermitDescription'] or '').split())
        address = (row['Address'] or '').strip()
        if (status.casefold() not in ISSUANCE_STATUSES or not address
                or not PRIMARY_HOME.search(scope) or OUTSIDE_SCOPE.search(scope)):
            continue
        permits.append(Permit(
            state='WA', jurisdiction='Bellevue', permit_number=number,
            issued_date=issued.isoformat(), permit_type='Single Family / New',
            building_use='Single Family', project_name='New primary single-family residence',
            address=address, units=1, status=status,
            source_name='Bellevue MyBuildingPermit issued search',
            source_url=SOURCE + 'PermitDetails/' + quote(number, safe='') + '/Bellevue',
            raw={
                'permitclass': 'Single Family', 'permittypedesc': 'New',
                'source_permit_type': row['PermitType'], 'source_status': status,
                'source_description': scope,
                'official_application_date': _source_day(row['AppliedDate']).isoformat()
                if row.get('AppliedDate') else None,
            },
        ))
    return permits, observed


def _public_form(session):
    page = session.get(SOURCE, timeout=25, allow_redirects=False)
    page.raise_for_status()
    form = SearchForm()
    if page.status_code == 200:
        form.feed(page.text)
    if not form.token:
        raise ValueError('Bellevue public search form is unavailable')
    return form


def _search_window(session, form, start, end):
    query = {
        'JurisId': '1', 'SearchBy': 'ProjectInfo', 'PermitNumber': '', 'ProjectName': '',
        'SelectedPermitTypes': 'BS', 'HouseBldgNum': '', 'StreetName': '', 'ParcelNum': '',
        'ContractorCompany': '', 'ContractorLicNum': '', 'ApplicantLastName': '',
        'SelectedDateRanges': 'Issued', 'FromDate': start.strftime('%m/%d/%Y'),
        'ToDate': end.strftime('%m/%d/%Y'), '__RequestVerificationToken': form.token,
    }
    response = session.post(
        SEARCH, data=query, timeout=30, allow_redirects=False,
        headers={'X-Requested-With': 'XMLHttpRequest', 'Referer': SOURCE,
                 'Origin': SOURCE.rstrip('/')},
    )
    response.raise_for_status()
    if (response.status_code != 200
            or response.headers.get('Content-Type', '').split(';', 1)[0] != 'application/json'):
        raise ValueError('Bellevue public issue-date search did not provide JSON')
    return _parse_issued(response.json(), start, end)


class BellevueCollector:
    name = 'Bellevue'
    source_url = SOURCE
    freshness_days = 14

    def collect(self, session=None, *, today=None):
        today = today or datetime.now(ZoneInfo('America/Los_Angeles')).date()
        if session is None:
            with requests.Session() as guest:
                guest.headers['User-Agent'] = 'WashingtonConstructionIntelligence/0.1 (public permit reports)'
                return self.collect(guest, today=today)

        form = _public_form(session)
        start = today - timedelta(days=WINDOW_DAYS - 1)
        boundary = start + timedelta(days=WINDOW_SLICE_DAYS)
        permits = []
        observed = {}
        for low, high in ((start, boundary - timedelta(days=1)), (boundary, today)):
            rows, seen = _search_window(session, form, low, high)
            if observed.keys() & seen.keys():
                raise ValueError('Bellevue issue-date windows have duplicate permit IDs')
            permits.extend(rows)
            observed.update(seen)
        latest = max((permit.issued_date for permit in permits), default='none in the queried window')
        return CollectionResult(
            self.name, permits, self.source_url,
            f'Public Bellevue BS issue-date search for {start} through {today}. '
            f'{len(observed)} dated IDs and {len(permits)} explicit new primary single-family permits. '
            f'Latest qualifying issuance: {latest}. This scope excludes additions, remodels, accessory '
            'units, multi-unit construction and descriptions without affirmative new primary-home work.',
            observed_count=len(observed), observed_dates=sorted(set(observed.values())),
        )
