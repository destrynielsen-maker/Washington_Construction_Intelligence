from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
import json
import re
import sys
import unittest

import requests

from washington_permits.classify import classify_permit
from washington_permits.collectors.bellevue import BellevueCollector, _parse_issued, _public_form, _search_window


START = date(2026, 11, 16)
MIDDLE = date(2026, 11, 30)
END = date(2026, 12, 6)
EXPECTED = {
    '25 126690 BS': '2026-11-17',
    '26 108402 BS': '2026-12-04',
    '26 108403 BS': '2026-12-04',
    '26 108404 BS': '2026-12-04',
    '26 108405 BS': '2026-12-04',
    '26 110212 BS': '2026-12-04',
}
EXCLUDED = {'25 118680 BS', '26 114414 BS', '26 104812 BS', '26 111957 BS'}


def source_date(day, hour=8):
    moment = datetime.fromisoformat(day).replace(hour=hour, tzinfo=timezone.utc)
    return f'/Date({int(moment.timestamp() * 1000)})/'


def permit_row(number, scope, issued='2026-12-04', status='Issued'):
    return {
        'Jurisdiction': 'Bellevue', 'PermitType': 'BS', 'Address': '100 Example St',
        'PermitNumber': number, 'PermitDescription': scope, 'PermitStatus': status,
        'AppliedDate': source_date('2026-10-01', 7), 'IssuedDate': source_date(issued),
    }


class BellevueTests(unittest.TestCase):
    def test_only_affirmative_primary_home_work_qualifies(self):
        fixture = [
            permit_row('26 108402 BS', 'New SFR with Attached Garage (1 of 4). Demo credit applied.'),
            permit_row('26 110212 BS', 'Remove existing house, construct new 2 story main house with garage.'),
            permit_row('26 114414 BS', 'Retain existing foundation and construct new and remodeled home.'),
            permit_row('26 104812 BS', 'New single-family residence, detached accessory dwelling unit.'),
            permit_row('26 118680 BS', 'Construct two (2) new SFRs with surface parking.'),
            permit_row('26 111957 BS', '2 story single family residence with attached garage.'),
            permit_row('26 108403 BS', 'New SFR with attached garage.', status='Ready to Issue'),
        ]
        permits, seen = _parse_issued(fixture, START, END)
        self.assertEqual(len(seen), len(fixture))
        self.assertEqual({p.permit_number for p in permits}, {'26 108402 BS', '26 110212 BS'})
        self.assertEqual(permits[0].raw['official_application_date'], '2026-10-01')
        self.assertEqual(permits[0].issued_date, '2026-12-04')
        self.assertTrue(classify_permit(permits[0]).qualifies)

    def test_rejects_partial_or_wrong_window_responses(self):
        row = permit_row('26 108402 BS', 'New SFR.')
        cases = [
            ({'error': 'connection failed'}, 'complete bounded permit list'),
            ([row, row], 'conflicting issuer, type or permit ID'),
            ([{**row, 'Jurisdiction': 'Kirkland'}], 'conflicting issuer, type or permit ID'),
            ([{**row, 'IssuedDate': source_date('2026-11-03')}], 'outside the public query'),
            ([{**row, 'IssuedDate': None}], 'missing an official issuance date'),
        ]
        for payload, problem in cases:
            with self.subTest(problem=problem), self.assertRaisesRegex(ValueError, problem):
                _parse_issued(payload, START, END)


class PermitDetail(HTMLParser):
    def __init__(self):
        super().__init__()
        self.words = []

    def handle_data(self, content):
        text = ' '.join(content.split())
        if text:
            self.words.append(text)


def hosted_check():
    with requests.Session() as guest:
        form = _public_form(guest)
        early, early_ids = _search_window(guest, form, START, MIDDLE - timedelta(days=1))
        recent, recent_ids = _search_window(guest, form, MIDDLE, END)
        assert not early_ids.keys() & recent_ids.keys()
        observed = {**early_ids, **recent_ids}
        accepted = {p.permit_number: p.issued_date for p in [*early, *recent]}
        assert len(early_ids) == 3 and len(recent_ids) == 7, observed
        assert observed.keys() - accepted.keys() == EXCLUDED, observed
        assert accepted == EXPECTED, accepted

    with requests.Session() as guest:
        combined, replayed = _search_window(guest, _public_form(guest), START, END)
        assert replayed == observed
        assert {p.permit_number: p.issued_date for p in combined} == accepted
        for permit in combined:
            record = guest.get(permit.source_url, timeout=25)
            record.raise_for_status()
            assert record.url == permit.source_url
            detail = PermitDetail()
            detail.feed(record.text)
            words = detail.words
            heading = words.index(f'Information for Permit #: {permit.permit_number}')
            jurisdiction = words[words.index('Jurisdiction:', heading) + 1]
            issued = words[words.index('Issued Date:', heading) + 1]
            assert jurisdiction.casefold() == 'bellevue'
            assert datetime.strptime(issued, '%m/%d/%Y').date().isoformat() == permit.issued_date
            assert classify_permit(permit).classification == 'SINGLE_FAMILY'
            assert permit.qualifies and re.search(r'new', permit.raw['source_description'], re.I)
            print(permit.permit_number, permit.issued_date, permit.source_url)

    current = BellevueCollector().collect(today=END)
    current_ids = {p.permit_number:p.issued_date for p in current.permits}
    assert all(current_ids.get(key) == day for key,day in accepted.items()), current_ids
    print(current.note)
    print(json.dumps({'exact_control_ids':accepted, 'rolling_issue_ids':current_ids, 'seen': current.observed_count}))


if __name__ == '__main__':
    if sys.argv[1:] == ['--hosted-bellevue']:
        hosted_check()
    else:
        unittest.main()
