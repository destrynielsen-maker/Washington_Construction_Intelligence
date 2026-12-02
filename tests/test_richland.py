from copy import deepcopy
from datetime import date
import json
import unittest
from urllib.parse import urlsplit

from washington_permits.classify import classify_permit
from washington_permits.collectors.richland import RichlandPermitCollector


TODAY = date(2026, 11, 30)
SITE = 'https://selfservice.ci.richland.wa.us/energov_prod/selfservice'
CRITERIA = {
    'Success': True,
    'Result': {
        'Keyword': '', 'ExactMatch': False, 'SearchModule': 1, 'FilterModule': 0,
        'SearchMainAddress': False, 'PageNumber': 0, 'PageSize': 0,
        'SortBy': 'relevance', 'SortAscending': True,
        'PermitCriteria': {
            'PermitTypeId': None, 'PermitStatusId': None, 'IssueDateFrom': None,
            'IssueDateTo': None, 'SearchMainAddress': False, 'EnableDescriptionSearch': False,
            'PageNumber': 0, 'PageSize': 0, 'SortBy': 'relevance', 'SortAscending': False,
        },
        'PermitSortList': [{'Key': 'relevance', 'Value': 'Relevance'},
                           {'Key': 'PermitNumber.keyword', 'Value': 'Permit Number'}],
    },
}


def _row(number, *, prefix='BLDRC', issued='2026-11-16', status='Issued',
         permit_type='Single Family Dwelling', workclass='Single Family Dwelling'):
    return {
        'CaseId': f'00000000-0000-4000-8000-{number:012x}',
        'CaseNumber': f'{prefix}-2026-{number:05d}',
        'CaseType': permit_type, 'CaseWorkclass': workclass, 'CaseStatus': status,
        'IssueDate': issued + 'T00:00:00', 'ApplyDate': '2026-11-01T00:00:00',
        'ModuleName': 2, 'Address': '12 EXAMPLE AVE', 'AddressDisplay': '12 EXAMPLE AVE',
        'ProjectName': None, 'Description': None,
        'CompanyName': 'EXAMPLE UNVERIFIED COMPANY', 'HolderFirstName': 'EXAMPLE OWNER',
    }


def _page(rows, total, pages):
    return {'Success': True, 'Result': {'EntityResults': rows, 'TotalFound': total,
                                        'TotalPages': pages, 'PermitsFound': 0}}


class _Response:
    def __init__(self, url, payload):
        self.url = url
        self.status_code = 200
        self.ok = True
        self.history = []
        self.payload = payload
        self.headers = {'Content-Type': 'text/html' if isinstance(payload, str) else 'application/json'}
        self.text = payload if isinstance(payload, str) else json.dumps(payload)
        self.content = self.text.encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, chunk_size):
        yield self.content

    def raise_for_status(self):
        return None

    def json(self):
        return deepcopy(self.payload)


class _Session:
    def __init__(self, *pages):
        self.headers = {}
        self.calls = []
        self.pages = iter(pages)

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, deepcopy(kwargs)))
        if method == 'GET' and url.rstrip('/') == SITE:
            return _Response(url, '<html><title>SelfService Public Site</title>City of Richland</html>')
        if method == 'GET' and url.endswith('/api/energov/search/criteria'):
            return _Response(url, CRITERIA)
        if method == 'POST' and url.endswith('/api/energov/search/search'):
            return _Response(url, next(self.pages))
        raise AssertionError(f'Unexpected source request {method} {url}')

    def get(self, url, **kwargs):
        return self.request('GET', url, **kwargs)

    def post(self, url, **kwargs):
        return self.request('POST', url, **kwargs)


def _collector():
    collector = RichlandPermitCollector()
    collector.page_size = 2
    collector.lookback_days = 14
    return collector


class RichlandTests(unittest.TestCase):
    def test_reconciles_native_pagination_and_publishes_two_exact_classes(self):
        residential = _row(1)
        commercial = _row(2, prefix='BLDCC', issued='2026-11-20', status='Complete',
                          permit_type='New Commercial Construction', workclass='New Commercial')
        remodel = _row(3, issued='2026-11-25', permit_type='Residential Remodel', workclass='Residential Remodel')
        session = _Session(_page([remodel, residential], 3, 2), _page([commercial], 3, 2))
        result = _collector().collect(session, today=TODAY)

        self.assertEqual([method for method, _, _ in session.calls], ['GET', 'GET', 'POST', 'POST'])
        for page, (_, _, request) in enumerate(session.calls[2:], 1):
            body = request['json']
            self.assertEqual((body['SearchModule'], body['FilterModule'], body['PageNumber'], body['PageSize']),
                             (2, 1, 0, 0))
            self.assertTrue(body['ExactMatch'])
            criteria = body['PermitCriteria']
            self.assertEqual((criteria['PageNumber'], criteria['PageSize']), (page, 2))
            self.assertEqual((criteria['PermitTypeId'], criteria['PermitStatusId']), ('none', 'none'))
            self.assertEqual((criteria['IssueDateFrom'], criteria['IssueDateTo']),
                             ('2026-11-16T08:00:00.000Z', '2026-11-29T08:00:00.000Z'))
            headers = {key.lower(): value for key, value in {**session.headers, **request.get('headers', {})}.items()}
            self.assertEqual(headers['tenantname'], 'RichlandWAProd')
            self.assertEqual(headers['tyler-tenanturl'], 'RichlandWAProd')
            self.assertNotIn('authorization', headers)

        self.assertEqual(result.observed_count, 3)
        self.assertEqual(set(result.observed_dates), {'2026-11-16', '2026-11-20', '2026-11-25'})
        permits = {permit.key: classify_permit(permit) for permit in result.permits}
        self.assertEqual(set(permits), {'WA|richland|bldrc-2026-00001', 'WA|richland|bldcc-2026-00002'})
        for row, expected in ((residential, 'SINGLE_FAMILY'), (commercial, 'COMMERCIAL')):
            permit = permits['WA|richland|' + row['CaseNumber'].lower()]
            self.assertTrue(permit.qualifies)
            self.assertEqual(permit.classification, expected)
            self.assertEqual(permit.issued_date, row['IssueDate'][:10])
            self.assertEqual(urlsplit(permit.source_url).fragment, '/permit/' + row['CaseId'])
            self.assertEqual(urlsplit(permit.source_url).hostname, 'selfservice.ci.richland.wa.us')
            self.assertIsNone(permit.owner)
            self.assertIsNone(permit.contractor)
            self.assertNotIn('EXAMPLE UNVERIFIED COMPANY', json.dumps(permit.to_dict()))
            self.assertNotIn('EXAMPLE OWNER', json.dumps(permit.to_dict()))

    def test_an_issued_nonbuilding_row_updates_observation_without_publication(self):
        utility = _row(1, permit_type='Right of Way - Utility', workclass='Utility', issued='2026-11-25')
        result = _collector().collect(_Session(_page([utility], 1, 1)), today=TODAY)
        self.assertEqual((result.observed_count, result.observed_dates), (1, ['2026-11-25']))
        self.assertEqual(result.permits, [])

    def test_invalid_issuance_scope_or_identity_rejects_the_search(self):
        first = _row(1)
        for label, change in (
            ('out of window', {'IssueDate': '2026-11-30T00:00:00'}),
            ('application date only', {'IssueDate': None}),
            ('impossible issue date', {'IssueDate': '2026-11-31T00:00:00'}),
            ('non-permit module', {'ModuleName': 1}),
            ('invalid detail identity', {'CaseId': 'not-a-uuid'}),
            ('duplicate permit number', {'CaseNumber': first['CaseNumber']}),
            ('duplicate detail identity', {'CaseId': first['CaseId']}),
        ):
            with self.subTest(label=label), self.assertRaises((ValueError, RuntimeError)):
                _collector().collect(_Session(_page([first, {**_row(2), **change}], 2, 1)), today=TODAY)

    def test_partial_or_inconsistent_page_ledgers_are_rejected(self):
        first = _page([_row(1), _row(2)], 3, 2)
        for label, second in (
            ('provider omitted last row', _page([], 3, 2)),
            ('total changed between pages', _page([_row(3)], 4, 2)),
            ('page count changed', _page([_row(3)], 3, 3)),
            ('provider reported error', {'Success': False, 'Result': {}}),
        ):
            with self.subTest(label=label), self.assertRaises((ValueError, RuntimeError)):
                _collector().collect(_Session(first, second), today=TODAY)


if __name__ == '__main__':
    unittest.main()
