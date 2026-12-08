"""City of Everett permits from its public, attributed TRAKiT dataset."""

from datetime import datetime, timedelta
import math
import re
from time import sleep
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from requests.adapters import HTTPAdapter

from ..models import Permit
from .base import CollectionResult, new_session


HOST = 'https://data.everettwa.gov'
DATASET = '3w3u-656c'
CATALOG = f'{HOST}/Responsive-and-Responsible-Government/Trakit-Permits/{DATASET}'
VIEW = f'{HOST}/api/views/{DATASET}.json'
RESOURCE = f'{HOST}/resource/{DATASET}.json'
TERMS = 'https://www.everettwa.gov/2464/Open-Data-Terms-of-Use-and-Privacy'
# The City supplies this exact attribution and disclaimer for inclusion by applications using its data.
NOTICE = (
    'The data made available here has been modified for use from its original source, which is the City of Everett. '
    'Neither the City of Everett nor the Information Technology Department makes any claims as to the '
    'completeness, timeliness, accuracy or content of any data contained in this application; makes any '
    'representation of any kind, including, but not limited to, warranty of the accuracy or fitness for a '
    'particular use; nor are any such warranties to be implied or inferred with respect to the information '
    'or data furnished herein. The data is subject to change as modifications and updates are complete. '
    "It is understood that the information contained in the web feed is being used at one's own risk."
)
PUBLISHER = 'City of Everett TRAKiT Open Data'
RESIDENTIAL = 'RESIDENTIAL BUILDING'
RESIDENTIAL_BASIC = 'RESIDENTIAL BASIC'
COMMERCIAL_BUILDING = 'COMMERCIAL BUILDING'
TYPES = (RESIDENTIAL, RESIDENTIAL_BASIC, COMMERCIAL_BUILDING)
FIELDS = {
    'permitno': 'text', 'recordid': 'text', 'issueddate': 'calendar_date', 'applieddate': 'calendar_date',
    'approveddate': 'calendar_date', 'permittype': 'text', 'permitsubtype': 'text', 'siteaddress': 'text',
    'permitdesc': 'text', 'jobvalue': 'number',
}
EVIDENCE_FIELDS = 'permitno,issueddate,applieddate,approveddate,siteaddress,permittype,permitsubtype'
PAGE_SIZE = 10
IDENTIFIER = re.compile(r'R?B\d{4}-\d{3,5}')
ADDRESS = re.compile(r'^\d+ [A-Z0-9][^,]*, EVERETT, WA, 982\d\d(?:-\d{4})?$')
ADDRESS_NOTE = re.compile(r'\b(?:unassigned|not assigned|tbd|unknown|pending)\b', re.I)
EXISTING_OR_ACCESSORY = re.compile(
    r'\b(?:tenant improvement|alteration|remodel|repair|demolition|accessory dwelling|detached adu)\b|'
    r'^(?:new\s+)?(?:garage|carport|shed|site work|foundation only)\b', re.I,
)
DETACHED = re.compile(r'\bnew\s+single[- ]family\s+(?:residence|dwelling|home)\b', re.I)
COMMERCIAL = re.compile(r'\b(?:new commercial|construct (?:a |an )?(?:new )?commercial)\b', re.I)
TOWNHOUSE_UNITS = re.compile(r'\b([2-9]|[1-9][0-9]+)\s*[- ]?units?\s+(?:TH|TOWNHOUSE|TOWNHOME)\b', re.I)


def _json(session, url, params=None):
    sleep(1.1)
    with session.get(url, params=params, timeout=(8, 22), allow_redirects=False) as response:
        response.raise_for_status()
        if (response.status_code != 200 or len(response.content) > 4_000_000
                or response.headers.get('Content-Type', '').split(';', 1)[0] != 'application/json'):
            raise ValueError('City of Everett Open Data returned an unexpected response')
        return response.json()


def _validate_view(payload):
    fields = {column.get('fieldName'): column.get('dataTypeName') for column in payload.get('columns', [])}
    if (payload.get('id') != DATASET or payload.get('name') != 'Trakit Permits'
            or 'permits issued by the City of Everett' not in payload.get('description', '')
            or any(fields.get(name) != data_type for name, data_type in FIELDS.items())):
        raise ValueError('City of Everett dataset identity or date schema changed')


def _day(value):
    return datetime.fromisoformat(value).date()


def _scope(row):
    description = ' '.join((row.get('permitdesc') or '').split())
    if not description or EXISTING_OR_ACCESSORY.search(description):
        return None
    subtype = row.get('permitsubtype')
    if row['permittype'] == RESIDENTIAL and subtype == 'NEW SINGLE FAMILY RESIDENCE (1-UNIT DWELLING)':
        if DETACHED.search(description):
            return 'New detached single-family dwelling', 'Single Family', 1
    elif row['permittype'] == COMMERCIAL_BUILDING and subtype == 'NEW COMMERCIAL BUILDING':
        if COMMERCIAL.search(description):
            return 'New primary commercial building', 'Commercial', None
    elif row['permittype'] == RESIDENTIAL_BASIC and subtype == 'NEW TOWNHOUSE BUILDING':
        if match := TOWNHOUSE_UNITS.search(description):
            return 'New townhouse building', 'Multifamily', int(match[1])
    return None


def _permit(row, issued):
    scope = _scope(row)
    if scope is None:
        return None
    address = ' '.join((row.get('siteaddress') or '').upper().split())
    if not ADDRESS.fullmatch(address) or ADDRESS_NOTE.search(address):
        return None
    number = row['permitno']
    if not IDENTIFIER.fullmatch(number):
        raise ValueError('City of Everett returned an unexpected new-building permit ID')
    permit_type, building_use, units = scope
    applied = _day(row['applieddate']) if row.get('applieddate') else None
    approved = _day(row['approveddate']) if row.get('approveddate') else None
    if any(value > issued for value in (applied, approved) if value):
        raise ValueError('City of Everett reported an application or approval after the issue date')
    valuation = float(row['jobvalue']) if row.get('jobvalue') else None
    if valuation is not None and (not math.isfinite(valuation) or valuation < 0):
        raise ValueError('City of Everett returned an invalid permit valuation')
    evidence = RESOURCE + '?' + urlencode({'permitno': number, '$select': EVIDENCE_FIELDS})
    return Permit(
        state='WA', jurisdiction='City of Everett', permit_number=number, issued_date=issued.isoformat(),
        permit_type=permit_type, building_use=building_use, project_name=permit_type, address=address,
        units=units, valuation=valuation, status='Issued', source_name=PUBLISHER, source_url=evidence,
        raw={
            'permitclass': building_use, 'permittypedesc': 'New', 'source_item_id': DATASET,
            'source_subtype': row['permitsubtype'], 'source_notice': NOTICE, 'source_terms_url': TERMS,
            'official_application_date': applied.isoformat() if applied else None,
            'official_review_approval_date': approved.isoformat() if approved else None,
        },
    )


def query_window(session, start, end):
    types = ','.join(f"'{permit_type}'" for permit_type in TYPES)
    criteria = (f"permittype in ({types}) AND issueddate >= '{start}T00:00:00' "
                f"AND issueddate < '{end}T00:00:00'")
    counter = {'$where': criteria, '$select': 'count(*) as n'}
    count = int(_json(session, RESOURCE, counter)[0]['n'])
    if not 0 <= count <= 1_000:
        raise ValueError('City of Everett issue-window count was out of bounds')
    dates, records, permits = {}, set(), []
    previous = None
    for offset in range(0, count, PAGE_SIZE):
        page = _json(session, RESOURCE, {
            '$where': criteria, '$select': ','.join(FIELDS), '$order': 'permitno ASC, recordid ASC',
            '$limit': PAGE_SIZE, '$offset': offset,
        })
        if not isinstance(page, list) or len(page) != min(PAGE_SIZE, count - offset):
            raise ValueError('City of Everett permit page did not match the published query count')
        for row in page:
            number, record_id = row['permitno'], row['recordid']
            issued = _day(row['issueddate'])
            key = (number, record_id)
            if (not number.strip() or not record_id.strip() or number in dates or record_id in records
                    or (previous is not None and key <= previous) or row['permittype'] not in TYPES
                    or not start <= issued < end):
                raise ValueError('City of Everett returned duplicate, misordered or out-of-scope issued records')
            previous = key
            dates[number] = issued.isoformat()
            records.add(record_id)
            if permit := _permit(row, issued):
                permits.append(permit)
    if _json(session, RESOURCE, counter) != [{'n': str(count)}]:
        raise ValueError('City of Everett issue-window count changed during collection')
    return dates, permits


class EverettCollector:
    name = 'City of Everett'
    source_url = CATALOG
    freshness_days = 17

    def collect(self, session=None, *, today=None):
        if session is None:
            with new_session() as public:
                public.mount(HOST + '/', HTTPAdapter(max_retries=0))
                return self.collect(public, today=today)
        today = today or datetime.now(ZoneInfo('America/Los_Angeles')).date()
        end = today - timedelta(days=(today.weekday() + 1) % 7)
        start = end - timedelta(days=14)
        _validate_view(_json(session, VIEW))
        dates, permits = query_window(session, start, end)
        latest = max((permit.issued_date for permit in permits), default='none in the searched window')
        note = (f'City-issued building records for the two completed reporting weeks from {start} through '
                f'{end - timedelta(days=1)}. {len(dates)} dated building IDs reconciled; {len(permits)} '
                f'new primary building permits with verified sites qualified. Latest qualifying issue: {latest}. '
                'Current permit status, inspection activity and missing sites are unavailable in this extract. '
                f'Publisher attribution and terms: {TERMS}')
        return CollectionResult(self.name, permits, self.source_url, note,
                                observed_count=len(dates), observed_dates=sorted(set(dates.values())))
