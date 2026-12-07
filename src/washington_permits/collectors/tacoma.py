"""Collect verified primary new buildings from the City of Tacoma's public permit map."""

from datetime import datetime, timedelta, timezone
from html import unescape
from math import isfinite
import re
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo

import requests

from ..models import Permit
from .base import CollectionResult


SOURCE = 'https://www.tacomapermits.org/permits-map'
ITEM = 'b2ce2f149c1447bdafc2b5f750cba1a7'
LAYER = ('https://services3.arcgis.com/SCwJH1pD8WSn5T5y/arcgis/rest/services/'
         'Accela_Permit_Data_(Tacoma)_DEV/FeatureServer/0')
QUERY = LAYER + '/query'
WINDOW_DAYS = 30
MAX_WINDOW_ROWS = 1_000
CHUNK_SIZE = 100
ID = re.compile(r'BLD[RC]N\d{2}-\d{4}')
HOME = re.compile(r'\b(?:build|construct|erect)\b.*\b(?:single[ -]family|SFD|SFR)\b', re.I)
MULTIFAMILY = re.compile(r'\b(?:multi[ -]?family|apartments?)\b.*\b(?:building|complex)\b', re.I)
OUTSIDE = re.compile(r'\b(?:ADUs?|DADUs?|accessory dwellings?|detached garages?|foundation only|'
                     r'tenant improvements?|remodels?|renovations?|alterations?|additions?)\b', re.I)
FIELDS = {
    'OBJECTID': 'esriFieldTypeOID',
    'permit_number': 'esriFieldTypeString',
    'permit_group': 'esriFieldTypeString',
    'permit_type': 'esriFieldTypeString',
    'permit_subtype': 'esriFieldTypeString',
    'permit_category': 'esriFieldTypeString',
    'current_status': 'esriFieldTypeString',
    'application_date': 'esriFieldTypeDate',
    'issued_date': 'esriFieldTypeDate',
    'address_line_1': 'esriFieldTypeString',
    'address_line_2': 'esriFieldTypeString',
    'description': 'esriFieldTypeString',
    'housing_units': 'esriFieldTypeSmallInteger',
    'valuation': 'esriFieldTypeInteger',
    'link': 'esriFieldTypeString',
}
EVIDENCE_FIELDS = ('permit_number,current_status,issued_date,application_date,permit_subtype,'
                   'description,housing_units')


def _json(session, url, **params):
    response = session.get(url, params={'f': 'json', **params}, timeout=(8, 25), allow_redirects=False)
    response.raise_for_status()
    if (response.status_code != 200 or len(response.content) > 3_000_000
            or response.headers.get('Content-Type', '').split(';', 1)[0] != 'application/json'):
        raise ValueError('Tacoma ArcGIS returned an unexpected public response')
    payload = response.json()
    if not isinstance(payload, dict) or 'error' in payload:
        raise ValueError('Tacoma ArcGIS returned an invalid query result')
    return payload


def _validate_layer(meta):
    fields = {f.get('name'): f.get('type') for f in meta.get('fields', [])}
    clock = meta.get('dateFieldsTimeReference') or {}
    if (meta.get('serviceItemId') != ITEM or meta.get('objectIdField') != 'OBJECTID'
            or 'Query' not in meta.get('capabilities', '').split(',')
            or clock.get('timeZoneIANA') != 'Etc/UTC' or clock.get('respectsDaylightSaving') is not False
            or any(fields.get(name) != kind for name, kind in FIELDS.items())):
        raise ValueError('Tacoma permit layer publisher or date schema changed')


def _calendar_date(epoch):
    # The City publishes these date-only fields as exact UTC midnight values.
    if type(epoch) is not int or epoch % 86_400_000:
        raise ValueError('Tacoma permit had an unrecognized source calendar date')
    return datetime.fromtimestamp(epoch / 1000, timezone.utc).date()


def _to_permit(row, issued):
    number, subtype = row['permit_number'], row['permit_subtype']
    description = ' '.join((row['description'] or '').split())
    units = row['housing_units']
    if row['current_status'] != 'Permit Issued' or OUTSIDE.search(description):
        return None
    if (number.startswith('BLDRN') and subtype == 'Residential' and units == 1
            and HOME.search(description)):
        building_use, label = 'Single Family', 'New primary single-family home'
    elif (number.startswith('BLDCN') and subtype == 'Commercial' and type(units) is int
          and units >= 3 and MULTIFAMILY.search(description)):
        building_use, label = 'Multifamily', 'New primary multifamily building'
    else:
        return None

    case = urlsplit(unescape(row['link'] or ''))
    address = (row['address_line_1'] or '').strip()
    valuation = row['valuation']
    if (case.scheme != 'https' or case.netloc != 'aca-prod.accela.com'
            or case.path.lower() != '/tacoma/urlrouting.ashx'
            or parse_qs(case.query).get('agencyCode') != ['TACOMA']
            or not re.search(r'\bTACOMA\s*,\s*WA\b', row['address_line_2'] or '', re.I)
            or not re.match(r'^\d+\s+\S', address)
            or (valuation is not None and (type(valuation) not in {int, float}
                                          or not isfinite(valuation) or valuation < 0))):
        raise ValueError('Tacoma issued building lacks verified issuer or address evidence')
    opened = _calendar_date(row['application_date']) if row['application_date'] is not None else None
    if opened is not None and opened > issued:
        raise ValueError('Tacoma permit was issued before its official application date')
    link = QUERY + '?' + urlencode({'f': 'html', 'returnGeometry': 'false',
                                   'where': f"permit_number = '{number}'", 'outFields': EVIDENCE_FIELDS})
    return Permit(
        state='WA', jurisdiction='Tacoma', permit_number=number, issued_date=issued.isoformat(),
        permit_type=label, building_use=building_use, project_name=label, address=address,
        units=units, valuation=valuation, status='Permit Issued', source_name='City of Tacoma Permit Dashboard',
        source_url=link, raw={
            'permitclass': building_use, 'permittypedesc': 'New', 'source_item_id': ITEM,
            'source_permit_subtype': subtype, 'source_description': description,
            'official_application_date': opened.isoformat() if opened is not None else None,
        },
    )


def query_window(session, start, end):
    where = ("permit_group = 'Permits' AND permit_type = 'Building' AND permit_category = 'New Building' "
             f"AND issued_date >= DATE '{start}' AND issued_date < DATE '{end + timedelta(days=1)}'")
    count = _json(session, QUERY, where=where, returnCountOnly='true').get('count')
    id_response = _json(session, QUERY, where=where, returnIdsOnly='true')
    ids = id_response.get('objectIds')
    if (type(count) is not int or not 0 <= count <= MAX_WINDOW_ROWS or not isinstance(ids, list)
            or id_response.get('objectIdFieldName') != 'OBJECTID' or len(ids) != count
            or any(type(i) is not int or i < 1 for i in ids) or len(set(ids)) != count):
        raise ValueError('Tacoma reported New Building count and object IDs disagree')

    observed, permits = {}, []
    ids.sort()
    for cursor in range(0, count, CHUNK_SIZE):
        batch = ids[cursor:cursor+CHUNK_SIZE]
        payload = _json(session, QUERY, where=where, objectIds=','.join(map(str, batch)),
                        outFields=','.join(FIELDS), returnGeometry='false')
        features = payload.get('features')
        if (payload.get('exceededTransferLimit') is True or not isinstance(features, list)
                or len(features) != len(batch)):
            raise ValueError('Tacoma feature batch does not reconcile to the object IDs')
        returned = set()
        for feature in features:
            row = feature.get('attributes')
            if not isinstance(row, dict) or row.keys() != FIELDS.keys():
                raise ValueError('Tacoma permit query did not return the requested permit fields')
            number = row['permit_number']
            if (not isinstance(number, str) or not ID.fullmatch(number) or number in observed
                    or row['OBJECTID'] in returned or row['OBJECTID'] not in batch
                    or (row['permit_group'], row['permit_type'], row['permit_category'])
                    != ('Permits', 'Building', 'New Building')):
                raise ValueError('Tacoma returned an invalid or duplicated permit identity')
            returned.add(row['OBJECTID'])
            issued = _calendar_date(row['issued_date'])
            if not start <= issued <= end:
                raise ValueError('Tacoma issuance date is outside the requested window')
            observed[number] = issued.isoformat()
            if permit := _to_permit(row, issued):
                permits.append(permit)
        if returned != set(batch):
            raise ValueError('Tacoma feature batch identities changed during collection')
    return observed, permits


class TacomaCollector:
    name = 'Tacoma'
    source_url = SOURCE
    freshness_days = 14

    def collect(self, session=None, *, today=None):
        today = today or datetime.now(ZoneInfo('America/Los_Angeles')).date()
        if session is None:
            with requests.Session() as owned:
                owned.headers['User-Agent'] = 'WashingtonConstructionIntelligence/0.1 (public permit reports)'
                return self.collect(owned, today=today)
        start = today - timedelta(days=WINDOW_DAYS - 1)
        _validate_layer(_json(session, LAYER))
        observed, permits = query_window(session, start, today)
        latest = max((p.issued_date for p in permits), default='none in the current window')
        note = (f'City of Tacoma ArcGIS New Building records issued {start} through {today}. '
                f'{len(observed)} dated permit IDs verified against the official count and object IDs. '
                f'{len(permits)} issued primary new single-family or multifamily buildings. '
                f'Latest qualifying official issue: {latest}. Accessory units, detached garages, '
                'trade records and other building types fall outside this scope.')
        return CollectionResult(self.name, permits, self.source_url, note,
                                observed_count=len(observed), observed_dates=sorted(set(observed.values())))
