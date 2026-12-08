"""Official City of Yakima issuance dates from its public BuildingPermits layer."""

from datetime import datetime, timedelta, timezone
import re
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from ..models import Permit
from .base import CollectionResult, new_session


LAYER = 'https://gis.yakimawa.gov/arcgis/rest/services/Planning/BuildingPermits/FeatureServer/0'
QUERY = LAYER + '/query'
ITEM = '6104409637724e28955cf08114ba4bc3'
PUBLISHER = 'City of Yakima Building Permits open data'
FIELDS = {
    'OBJECTID': 'esriFieldTypeOID',
    'PermitID': 'esriFieldTypeString',
    'PermitType': 'esriFieldTypeString',
    'PermitStatus': 'esriFieldTypeString',
    'ProjectDescription': 'esriFieldTypeString',
    'SiteStreet': 'esriFieldTypeString',
    'SiteCity': 'esriFieldTypeString',
    'IssuedOnDate': 'esriFieldTypeDate',
    'SubmittedOnDate': 'esriFieldTypeDate',
}
BATCH_SIZE = 100
PERMIT_ID = re.compile(r'B\d{6}')
HOME = re.compile(r'^(?:(?:construction of\s+(?:a\s+)?|construct\s+(?:a\s+)?)?new\s+)(?:single[ -]family(?:\s+(?:residence|home|dwelling))?|sfr|sfd)\b', re.I)
SMALL_MULTI = re.compile(r'^(?:new\s+(?:construction of\s+(?:a\s+)?)?|(?:construct|build)\s+(?:a\s+)?new\s+)(tri[ -]?plex|four[ -]?plex)\b', re.I)
APARTMENTS = re.compile(r'^(?:build|construct)\s+(?:a\s+)?(?:new\s+)?apartment building\s+with\s+(?:a total of\s+)?([1-9]\d*)\s+units?\b', re.I)


def _json(session, url, **params):
    with session.get(url, params={'f': 'json', **params}, timeout=(8, 25), allow_redirects=False) as response:
        response.raise_for_status()
        if (response.status_code != 200 or len(response.content) > 4_000_000
                or response.headers.get('Content-Type', '').split(';', 1)[0] != 'application/json'):
            raise ValueError('City of Yakima ArcGIS returned an unexpected public response')
        data = response.json()
    if not isinstance(data, dict) or 'error' in data:
        raise ValueError('City of Yakima ArcGIS returned an invalid query result')
    return data


def _validate_layer(metadata):
    fields = {field['name']: field['type'] for field in metadata.get('fields', [])}
    clock = metadata.get('dateFieldsTimeReference') or {}
    if (metadata.get('serviceItemId') != ITEM or metadata.get('objectIdField') != 'OBJECTID'
            or 'Query' not in metadata.get('capabilities', '').split(',')
            or clock.get('timeZone') != 'UTC' or clock.get('respectsDaylightSaving') is not False
            or any(fields.get(name) != field_type for name, field_type in FIELDS.items())):
        raise ValueError('City of Yakima permit layer identity or date schema changed')


def _calendar_date(epoch):
    if type(epoch) is not int or epoch % 86_400_000:
        raise ValueError('City of Yakima permit had an unrecognized calendar date')
    return datetime.fromtimestamp(epoch / 1000, timezone.utc).date()


def _permit(row, issued):
    if row['PermitStatus'] != 'ISSUED' or (row['SiteCity'] or '').strip().upper() != 'YAKIMA':
        return None
    description = ' '.join((row['ProjectDescription'] or '').split())
    permit_type = row['PermitType']
    if permit_type == 'BLD-RES-SFR' and HOME.match(description):
        use, units = 'Single Family', 1
    elif permit_type == 'BLD-RES-MFR' and (match := SMALL_MULTI.match(description)):
        use, units = 'Multifamily', 3 if match[1].lower().startswith('tri') else 4
    elif permit_type == 'BLD-COM-NEW' and (match := APARTMENTS.match(description)) and int(match[1]) >= 3:
        use, units = 'Multifamily', int(match[1])
    else:
        return None

    number = row['PermitID']
    address = (row['SiteStreet'] or '').strip()
    opened = _calendar_date(row['SubmittedOnDate']) if row['SubmittedOnDate'] is not None else None
    if not PERMIT_ID.fullmatch(number) or not re.match(r'^\d+\s+\S', address) or (opened and opened > issued):
        raise ValueError('City of Yakima issued building lacked a verified permit ID, address or date')
    label = 'New primary ' + ('single-family home' if use == 'Single Family' else 'multifamily building')
    evidence = QUERY + '?' + urlencode({
        'f': 'pjson', 'where': f"PermitID = '{number}'", 'returnGeometry': 'false',
        'outFields': ','.join(name for name in FIELDS if name != 'OBJECTID'),
    })
    return Permit(
        state='WA', jurisdiction='City of Yakima', permit_number=number, issued_date=issued.isoformat(),
        permit_type=label, building_use=use, project_name=label, address=address, units=units, status='Issued',
        source_name=PUBLISHER, source_url=evidence, raw={
            'permitclass': use, 'permittypedesc': 'New', 'source_item_id': ITEM,
            'source_description': description, 'source_permit_type': permit_type,
            'site_city': row['SiteCity'], 'official_application_date': opened.isoformat() if opened else None,
        },
    )


def query_window(session, start, end):
    where = (f"IssuedOnDate >= TIMESTAMP '{start} 00:00:00' "
             f"AND IssuedOnDate < TIMESTAMP '{end + timedelta(days=1)} 00:00:00'")
    count = _json(session, QUERY, where=where, returnCountOnly='true').get('count')
    index = _json(session, QUERY, where=where, returnIdsOnly='true')
    ids = index.get('objectIds')
    if count == 0 and 'objectIds' in index and ids is None:
        ids = []
    if (type(count) is not int or not 0 <= count <= 5_000 or not isinstance(ids, list)
            or index.get('objectIdFieldName') != 'OBJECTID' or len(ids) != count
            or any(type(number) is not int or number < 1 for number in ids) or len(set(ids)) != count):
        raise ValueError('City of Yakima official count and object IDs disagree')

    dates, permits = {}, []
    ids.sort()
    for start_index in range(0, count, BATCH_SIZE):
        batch = set(ids[start_index:start_index + BATCH_SIZE])
        payload = _json(session, QUERY, where=where, objectIds=','.join(map(str, sorted(batch))),
                        outFields=','.join(FIELDS), returnGeometry='false')
        features = payload.get('features')
        if (payload.get('exceededTransferLimit') or not isinstance(features, list) or len(features) != len(batch)):
            raise ValueError('City of Yakima permit feature batch was incomplete')
        observed = set()
        for feature in features:
            row = feature.get('attributes')
            if not isinstance(row, dict) or row.keys() != FIELDS.keys():
                raise ValueError('City of Yakima response did not return the requested fields')
            number, object_id = row['PermitID'], row['OBJECTID']
            if (not isinstance(number, str) or not number.strip() or number in dates
                    or type(object_id) is not int or object_id not in batch or object_id in observed):
                raise ValueError('City of Yakima returned an invalid or duplicate permit identity')
            issued = _calendar_date(row['IssuedOnDate'])
            if not start <= issued <= end:
                raise ValueError('City of Yakima issue date is outside the requested window')
            observed.add(object_id)
            dates[number] = issued.isoformat()
            if permit := _permit(row, issued):
                permits.append(permit)
        if observed != batch:
            raise ValueError('City of Yakima object IDs changed during collection')
    return dates, permits


class YakimaCityCollector:
    name = 'City of Yakima'
    source_url = LAYER + '?f=pjson'
    freshness_days = 14

    def collect(self, session=None, *, today=None):
        if session is None:
            with new_session() as public:
                return self.collect(public, today=today)
        today = today or datetime.now(ZoneInfo('America/Los_Angeles')).date()
        start = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
        _validate_layer(_json(session, LAYER))
        dates, permits = query_window(session, start, today)
        latest = max((permit.issued_date for permit in permits), default='none in the current window')
        note = (f'City of Yakima reports issue dates {start} through {today}. '
                f'{len(dates)} dated records matched the official count and object IDs. '
                f'{len(permits)} issued primary single-family or multifamily buildings matched. '
                f'Latest qualifying official issue: {latest}. Commercial-only, accessory, trade and '
                'other permits fall outside this collection. Yakima County reports separately.')
        return CollectionResult(self.name, permits, self.source_url, note,
                                observed_count=len(dates), observed_dates=sorted(set(dates.values())))
