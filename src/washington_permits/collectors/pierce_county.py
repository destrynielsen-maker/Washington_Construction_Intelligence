"""New detached homes in the official Pierce County geocoded permit extract."""

from datetime import date, datetime, timedelta
import math
import re
from time import sleep
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from requests.adapters import HTTPAdapter

from ..models import Permit
from .base import CollectionResult, new_session


HOST = 'https://open.piercecountywa.gov'
DATASET = 'nhnt-v7ka'
CATALOG = f'{HOST}/Maps-and-Geospatial/Permits-Pierce-County/{DATASET}'
VIEW = f'{HOST}/api/views/{DATASET}.json'
RESOURCE = f'{HOST}/resource/{DATASET}.json'
TERMS = 'https://matterhorn.piercecountywa.gov/disclaimer/PierceCountyGISDataTermsofUse.pdf'
NOTICE = 'Pierce County GIS data is provided as is, without warranty. ' + TERMS
PUBLISHER = 'Pierce County Planning and Public Works Open Data'
DEPARTMENT = '*BUILDING*'
TYPES = ('Construction Residential', 'Construction Commercial')
FIELDS = {
    'objectid': 'number', 'applicationnumber': 'number', 'applicationdept': 'text',
    'applicationtype': 'text', 'applicationstatus': 'text', 'siteaddress': 'text',
    'worktype': 'text', 'buildingtype': 'text', 'housingtype': 'text',
    'issueddate': 'date', 'applicationdate': 'date', 'buildingvaluation': 'number',
    'dwellingunits': 'text', 'workdescription': 'text',
}
EVIDENCE_FIELDS = 'applicationnumber,issueddate,siteaddress,applicationstatus,applicationtype,worktype,buildingtype,housingtype,dwellingunits,workdescription'
PAGE_SIZE = 100
IDENTIFIER = re.compile(r'[1-9][0-9]*')
ADDRESS = re.compile(r'^\d+\s+[A-Z0-9]')
ADDRESS_NOTE = re.compile(r'\b(?:address note|address for|unassigned|not assigned|tbd)\b|\b\d+\s+to\s+\d+\b', re.I)
HOME = re.compile(
    r'^construct\s+(?:(?:a|an|new|detached)\s+)*'
    r'(?:\d+[- ](?:story|storey|bedroom|bdrm)\s+)*(?:detached\s+)?'
    r'single[- ]family\s+(?:residence|home|dwelling)\b', re.I,
)


def _json(session, url, params=None):
    # The SODA publisher requests a one-second crawl delay.
    sleep(1.1)
    with session.get(url, params=params, timeout=(8, 22), allow_redirects=False) as response:
        response.raise_for_status()
        if (response.status_code != 200 or len(response.content) > 4_000_000
                or response.headers.get('Content-Type', '').split(';', 1)[0] != 'application/json'):
            raise ValueError('Pierce County Open Data returned an unexpected response')
        return response.json()


def _validate_view(payload):
    fields = {column.get('fieldName'): column.get('dataTypeName') for column in payload.get('columns', [])}
    department = payload.get('metadata', {}).get('custom_fields', {}).get('Publishing', {}).get('Department')
    if (payload.get('id') != DATASET or payload.get('name') != 'Permits - Pierce County'
            or department != 'Planning and Public Works'
            or any(fields.get(name) != data_type for name, data_type in FIELDS.items())):
        raise ValueError('Pierce County public permit dataset identity or date schema changed')


def _day(value):
    return datetime.fromisoformat(value).date()


def _permit(row, issued):
    if (row['applicationtype'] != TYPES[0] or row.get('worktype') != 'New Structure'
            or row.get('buildingtype') != 'House/plex' or row.get('housingtype') != 'Standard'
            or row.get('dwellingunits') != '1'
            or row['applicationstatus'] not in {'Issued', 'Final', 'Completed'}
            or not HOME.match(' '.join((row.get('workdescription') or '').split()))):
        return None
    address = ' '.join((row.get('siteaddress') or '').upper().split())
    if not ADDRESS.match(address) or ADDRESS_NOTE.search(address):
        return None
    applied = _day(row['applicationdate']) if row.get('applicationdate') else None
    if applied and applied > issued:
        raise ValueError('Pierce County issue date precedes the reported application date')
    number = row['applicationnumber']
    evidence = RESOURCE + '?' + urlencode({'applicationnumber': number, '$select': EVIDENCE_FIELDS})
    valuation = float(row['buildingvaluation']) if row.get('buildingvaluation') else None
    if valuation is not None and (not math.isfinite(valuation) or valuation < 0):
        raise ValueError('Pierce County returned an invalid permit valuation')
    return Permit(
        state='WA', jurisdiction='Pierce County', permit_number=number, issued_date=issued.isoformat(),
        permit_type='New detached single-family dwelling', building_use='Single Family',
        project_name='New detached single-family dwelling', address=address, units=1, valuation=valuation,
        status=row['applicationstatus'], source_name=PUBLISHER, source_url=evidence,
        raw={
            'permitclass': 'Single Family', 'permittypedesc': 'New', 'source_item_id': DATASET,
            'source_object_id': row['objectid'], 'source_notice': NOTICE,
            'official_application_date': applied.isoformat() if applied else None,
        },
    )


def query_window(session, start, end):
    criteria = (f"applicationdept = '{DEPARTMENT}' AND applicationtype in ('{TYPES[0]}','{TYPES[1]}') "
                f"AND issueddate >= '{start}T00:00:00' AND issueddate < '{end}T00:00:00'")
    count_params = {'$where': criteria, '$select': 'count(*) as n'}
    count = int(_json(session, RESOURCE, count_params)[0]['n'])
    if not 0 <= count <= 5_000:
        raise ValueError('Pierce County date-window count was out of bounds')
    dates, permits = {}, []
    prior_object = 0
    for offset in range(0, count, PAGE_SIZE):
        page = _json(session, RESOURCE, {
            '$where': criteria, '$select': ','.join(FIELDS), '$order': 'objectid ASC',
            '$limit': PAGE_SIZE, '$offset': offset,
        })
        if not isinstance(page, list) or len(page) != min(PAGE_SIZE, count - offset):
            raise ValueError('Pierce County permit page did not match the published query count')
        for row in page:
            number, object_id = row['applicationnumber'], int(row['objectid'])
            issued = _day(row['issueddate'])
            if (row['applicationdept'] != DEPARTMENT or row['applicationtype'] not in TYPES
                    or not IDENTIFIER.fullmatch(number) or number in dates
                    or object_id <= prior_object or not start <= issued < end):
                raise ValueError('Pierce County returned duplicate, misordered or out-of-scope issued records')
            dates[number] = issued.isoformat()
            prior_object = object_id
            if permit := _permit(row, issued):
                permits.append(permit)
    if _json(session, RESOURCE, count_params) != [{'n': str(count)}]:
        raise ValueError('Pierce County permit count changed during collection')
    return dates, permits


class PierceCountyCollector:
    name = 'Pierce County'
    source_url = CATALOG
    freshness_days = 17

    def collect(self, session=None, *, today=None):
        if session is None:
            with new_session() as public:
                # Avoid immediate transport retries on a publisher with a crawl delay.
                public.mount(HOST + '/', HTTPAdapter(max_retries=0))
                return self.collect(public, today=today)
        today = today or datetime.now(ZoneInfo('America/Los_Angeles')).date()
        end = today - timedelta(days=(today.weekday() + 1) % 7)
        start = end - timedelta(days=14)
        _validate_view(_json(session, VIEW))
        dates, permits = query_window(session, start, end)
        latest = max((permit.issued_date for permit in permits), default='none in the searched window')
        note = (f'County-issued geocoded building records for {start} through {end - timedelta(days=1)}. '
                f'{len(dates)} dated building IDs reconciled. {len(permits)} explicit new detached homes qualified. '
                f'Latest qualifying issue: {latest}. '
                'The scheduled query uses the two completed reporting weeks. The extract omits permits '
                'without mapped locations, and this collector excludes unclear addresses, other building types, '
                'accessory work, Tacoma and other issuers. ' + NOTICE)
        return CollectionResult(self.name, permits, self.source_url, note,
                                observed_count=len(dates), observed_dates=sorted(set(dates.values())))
