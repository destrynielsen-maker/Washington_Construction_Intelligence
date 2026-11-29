"""Dated new-building records from the City of Liberty Lake's public GIS."""
from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
from math import isfinite
import re
from urllib.parse import urlencode
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

import requests

from ..models import Permit
from .base import CollectionResult


SOURCE = 'https://cityoflibertylake-coll.hub.arcgis.com/'
SOURCE_NAME = 'City of Liberty Lake ArcGIS issued building permits'
SEARCH = 'https://www.arcgis.com/sharing/rest/search'
ITEM = 'https://www.arcgis.com/home/item.html?id='
PUBLISHER = 'MEdwards2022'
QUERY = f'owner:{PUBLISHER} AND type:"Feature Service" AND title:"Permits Issued"'
USER_AGENT = 'WashingtonConstructionIntelligence/0.1 (+public-permit-research; respectful polling)'
SERVICE_HOST = 'https://services.arcgis.com'
SERVICE = re.compile(r'https://services\.arcgis\.com/sAiTgWHcD4FbRdCu/arcgis/rest/services/'
                     r'Permits_Issued_[A-Za-z0-9_-]+/FeatureServer', re.I)
TITLE = re.compile(r'Permits Issued to Date: (\d{2}[-/]\d{2}[-/]\d{4}) - (\d{2}[-/]\d{2}[-/]\d{4})', re.I)
PERMIT_ID = re.compile(r'[A-Z][A-Z0-9-]{2,39}')
FIELDS = {
    'FID': 'esriFieldTypeOID', 'PERMIT_NUM': 'esriFieldTypeString', 'Date_Issued': 'esriFieldTypeDate',
    'SEL_PERMITTYPE': 'esriFieldTypeString', 'SEL_SUBTYPE': 'esriFieldTypeString',
    'SEL_TYPEOFWORK': 'esriFieldTypeString', 'SEL_BLDGUSE': 'esriFieldTypeString',
    'NUM_UNITS': 'esriFieldTypeInteger', 'Primary_Address': 'esriFieldTypeString',
    'Total_Valuation': 'esriFieldTypeSingle',
}
SINGLE_FAMILY = ('Residential', 'Building', 'New', 'Single Family')
COMMERCIAL = ('Commercial', 'Building', 'New', 'Commercial')
MAX_ROWS = 2000


@dataclass(frozen=True)
class Publication:
    start: date
    end: date
    url: str
    item_id: str


def _read(session, url, *, params=None, limit=1_500_000):
    with session.get(url, params=params, timeout=(5, 18), stream=True, allow_redirects=False,
                     headers={'User-Agent': USER_AGENT}) as response:
        status = response.status_code
        if status != 200:
            return status, '', b''
        body = bytearray()
        for block in response.iter_content(chunk_size=65_536):
            body.extend(block)
            if len(body) > limit:
                raise ValueError('Liberty Lake ArcGIS response exceeds the permitted size')
        return status, response.headers.get('Content-Type', '').split(';', 1)[0].lower(), bytes(body)


def _policy(session, host, paths):
    url = host + '/robots.txt'
    status, media, content = _read(session, url, limit=65_536)
    # ArcGIS does not provide a robots resource at the services host (HTTP 403).
    # Query resources still must return public HTTP 200 without a redirect.
    if status == 404 or (status == 403 and host == SERVICE_HOST):
        return
    if status != 200 or media == 'text/html':
        raise ValueError('Liberty Lake ArcGIS crawler rules could not be verified')
    rules = RobotFileParser(url)
    rules.parse(content.decode('utf-8-sig').splitlines())
    if not all(rules.can_fetch(USER_AGENT, path) for path in paths):
        raise ValueError('Liberty Lake ArcGIS crawler rules disallow access')


def _get_json(session, url, **params):
    status, media, body = _read(session, url, params={'f': 'json', **params})
    if status != 200 or media != 'application/json':
        raise ValueError(f'Liberty Lake ArcGIS did not return public JSON (HTTP {status})')
    payload = json.loads(body)
    if not isinstance(payload, dict) or 'error' in payload:
        raise ValueError('Liberty Lake ArcGIS query returned an invalid result')
    return payload


def _publications(payload, today):
    rows = payload.get('results')
    if not isinstance(rows, list) or payload.get('total') != len(rows) or payload.get('nextStart') != -1:
        raise ValueError('Liberty Lake publisher discovery did not return a complete result')
    reports = {}
    for row in rows:
        match = TITLE.fullmatch(row.get('title', ''))
        if not match:
            continue
        start, end = [datetime.strptime(value.replace('-', '/'), '%m/%d/%Y').date() for value in match.groups()]
        if end.year not in {today.year, today.year - 1}:
            continue
        url, item_id = row.get('url', ''), row.get('id', '')
        if (not SERVICE.fullmatch(url) or not re.fullmatch(r'[a-f0-9]{32}', item_id)
                or row.get('type') != 'Feature Service' or row.get('owner') != PUBLISHER
                or row.get('access') != 'public' or row.get('licenseInfo')):
            raise ValueError('Liberty Lake issuer, public access or terms could not be verified')
        if (start != date(end.year, 1, 1) or end.day != monthrange(end.year, end.month)[1]
                or end > today or end in reports):
            raise ValueError('Liberty Lake publisher has a conflicting or incomplete report period')
        reports[end] = Publication(start, end, url, item_id)
    if not reports:
        raise ValueError('Liberty Lake publisher has no verified issued-permit reports')
    return reports


def _windows(reports):
    latest = reports[max(reports)]
    recent_month = latest.end.replace(day=1)
    previous_end = recent_month - timedelta(days=1)
    previous_start = previous_end.replace(day=1)
    if previous_start >= latest.start:
        return [(latest, previous_start, latest.end)]
    previous = reports.get(previous_end)
    if previous is None:
        raise ValueError('Liberty Lake year rollover has no verified prior December report')
    return [(previous, previous_start, previous_end), (latest, recent_month, latest.end)]


def _limit(payload, report):
    fields = {row.get('name'): row.get('type') for row in payload.get('fields', [])}
    clock = payload.get('dateFieldsTimeReference') or {}
    maximum = payload.get('maxRecordCount')
    if (payload.get('serviceItemId') != report.item_id or payload.get('copyrightText')
            or payload.get('objectIdField') != 'FID' or 'Query' not in payload.get('capabilities', '').split(',')
            or any(fields.get(name) != kind for name, kind in FIELDS.items())
            or clock.get('timeZoneIANA') != 'Etc/UTC' or clock.get('respectsDaylightSaving') is not False
            or type(maximum) is not int or maximum < 1):
        raise ValueError('Liberty Lake issued layer schema or attribution could not be verified')
    return min(maximum, MAX_ROWS)


def _issue_date(value, start, end):
    # The published UTC timestamps represent midnight in Liberty Lake, where
    # the date uses UTC-07 or UTC-08. Both encode the same UTC calendar date.
    if type(value) is not int or value % 86_400_000 not in {25_200_000, 28_800_000}:
        raise ValueError('Liberty Lake permit has an unrecognized issue timestamp')
    issued = datetime.fromtimestamp(value / 1000, timezone.utc).date()
    if not start <= issued <= end:
        raise ValueError('Liberty Lake permit issue date is outside the selected report')
    return issued


def _lead(row, number, issued, report):
    scope = tuple(row[name] for name in ('SEL_PERMITTYPE', 'SEL_SUBTYPE', 'SEL_TYPEOFWORK', 'SEL_BLDGUSE'))
    if scope not in {SINGLE_FAMILY, COMMERCIAL}:
        return None
    building_use = scope[-1]
    address, value, units = row['Primary_Address'], row['Total_Valuation'], row['NUM_UNITS']
    if (not isinstance(address, str) or not re.match(r'^\d+\s+\S', address.strip())
            or (value is not None and (type(value) not in {int, float} or not isfinite(value) or value < 0))
            or (scope == SINGLE_FAMILY and (type(units) is not int or units != 1))):
        raise ValueError('Liberty Lake new building has invalid address, units or valuation')
    label = 'New single-family dwelling' if scope == SINGLE_FAMILY else 'New commercial building'
    detail = urlencode({'where': f"PERMIT_NUM = '{number}'", 'outFields': ','.join(FIELDS),
                        'returnGeometry': 'false', 'f': 'pjson'})
    return Permit(state='WA', jurisdiction='Liberty Lake', permit_number=number, issued_date=issued.isoformat(),
                  permit_type=label, building_use=building_use, project_name=label, address=address.strip(),
                  valuation=value, units=1 if scope == SINGLE_FAMILY else None, status='Issued',
                  source_name=SOURCE_NAME, source_url=f'{report.url}/0/query?{detail}', raw={
                      'permitclass': building_use, 'permittypedesc': 'New', 'source_permit_type': scope[0],
                      'source_permit_subtype': scope[1], 'source_building_use': building_use,
                      'source_item_id': report.item_id, 'source_period_end': report.end.isoformat(),
                  })


def _records(payload, ids, count, report, start, end):
    rows, fids, observed, permits = payload.get('features'), set(), {}, []
    if (payload.get('objectIdFieldName') != 'FID' or payload.get('exceededTransferLimit') is True
            or not isinstance(rows, list) or len(rows) != count):
        raise ValueError('Liberty Lake permit features do not reconcile to the published count')
    for feature in rows:
        row = feature.get('attributes')
        if not isinstance(row, dict) or row.keys() != FIELDS.keys():
            raise ValueError('Liberty Lake feature did not return the requested permit fields')
        fid, number = row['FID'], row['PERMIT_NUM']
        if (type(fid) is not int or fid not in ids or fid in fids
                or not isinstance(number, str) or not PERMIT_ID.fullmatch(number) or number in observed):
            raise ValueError('Liberty Lake permit identity was invalid or duplicated')
        fids.add(fid)
        issued = _issue_date(row['Date_Issued'], start, end)
        observed[number] = issued
        if permit := _lead(row, number, issued, report):
            permits.append(permit)
    months = {day.replace(day=1) for day in observed.values()}
    if fids != ids or months != {start.replace(day=1), end.replace(day=1)}:
        raise ValueError('Liberty Lake permit rows do not cover the requested dates and object IDs')
    return observed, permits


def _query_window(session, report, start, end):
    layer = report.url + '/0'
    maximum = _limit(_get_json(session, layer), report)
    query = layer + '/query'
    where = f"Date_Issued >= DATE '{start}' AND Date_Issued < DATE '{end + timedelta(days=1)}'"
    count = _get_json(session, query, where=where, returnCountOnly='true').get('count')
    identity = _get_json(session, query, where=where, returnIdsOnly='true')
    ids = identity.get('objectIds')
    if (type(count) is not int or not 1 <= count < maximum or not isinstance(ids, list)
            or identity.get('objectIdFieldName') != 'FID' or len(ids) != count
            or any(type(fid) is not int or fid < 1 for fid in ids) or len(set(ids)) != count):
        raise ValueError('Liberty Lake permit count and object IDs did not reconcile within the query bound')
    rows = _get_json(session, query, where=where, outFields=','.join(FIELDS), returnGeometry='false')
    return _records(rows, set(ids), count, report, start, end)


class LibertyLakePermitCollector:
    name = 'Liberty Lake'
    source_url = SOURCE
    freshness_days = 45

    def collect(self, session=None, *, today=None):
        today = today or datetime.now(ZoneInfo('America/Los_Angeles')).date()
        if session is None:
            with requests.Session() as owned:
                return self.collect(owned, today=today)
        _policy(session, 'https://www.arcgis.com', (SEARCH,))
        reports = _publications(_get_json(session, SEARCH, q=QUERY, num=50), today)
        windows = _windows(reports)
        _policy(session, SERVICE_HOST, tuple(report.url + '/0' + suffix
                for report, _, _ in windows for suffix in ('', '/query')))
        observed, permits = {}, []
        for report, start, end in windows:
            seen, accepted = _query_window(session, report, start, end)
            if observed.keys() & seen.keys():
                raise ValueError('Liberty Lake permit ID repeats across report periods')
            observed.update(seen)
            permits.extend(accepted)
        latest, _, covered_through = windows[-1]
        dates = sorted({value.isoformat() for value in observed.values()})
        note = (f'Official City of Liberty Lake issued permit records, {windows[0][1]} through {covered_through}. '
                f'{len(observed)} dated permits verified against the source count and IDs; {len(permits)} explicit '
                'new single-family or commercial buildings. Latest issued date observed: ' + dates[-1] + '.')
        return CollectionResult(self.name, permits, ITEM + latest.item_id, note,
                                observed_count=len(observed), observed_dates=dates)
