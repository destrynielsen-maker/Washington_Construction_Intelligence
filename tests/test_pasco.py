from datetime import date
import csv
from io import StringIO
import unittest
from unittest.mock import Mock

from washington_permits.classify import classify_permit
from washington_permits.collectors import pasco


TODAY = date(2026, 11, 28)
START = date(2026, 11, 22)


def _record(number):
    row = dict.fromkeys(pasco.COLUMNS, '')
    row.update(PERMIT_NO=number, SITE_ADDR='12 EXAMPLE DR', STATUS='ISSUED',
               CONTRACTOR_NAME='EXAMPLE HOMES', PERMITTYPE='RESIDENTIAL NEW CONSTRUCTION',
               PERMITSUBTYPE='SFDU', ISSUED='11/25/2026', JOBVALUE='$123,456.00',
               OWNER_NAME='EXAMPLE OWNER', APPLICANT_NAME='EXAMPLE APPLICANT')
    return row


def _html(total=None, visible=()):
    rows = ''.join('<tr class="rgRow">' + ''.join(f'<td>{row[field]}</td>' for field in pasco.COLUMNS)
                   + '</tr>' for row in visible)
    results = (f'<span id="cplMain_lblMoreResults">Your search returned {total} total record(s).</span>'
               + '<table>' + rows + '</table>') if total is not None else ''
    return f"""
        <form method="post" action="./permit.aspx">
          <input type="hidden" name="__VIEWSTATE" value="public-guest-form">
          <select><option value="Permit_Main.ISSUED">ISSUED</option></select>
          <select><option value="AT LEAST">At Least</option></select>
          <input type="button" name="{pasco.SEARCH}" onclick="javascript:__doPostBack('{pasco.SEARCH}','')">
          <input type="button" name="{pasco.EXPORT}" onclick="javascript:__doPostBack('{pasco.EXPORT}','')">
          {results}
        </form>
    """


def _export(rows):
    buffer = StringIO()
    writer = csv.DictWriter(buffer, pasco.COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode('utf-8-sig')


class _Response:
    def __init__(self, status, body=b'', **headers):
        self.status_code = status
        self.headers = headers
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, chunk_size):
        yield self.body


class PascoTests(unittest.TestCase):
    def test_guest_export_reconciles_rows_beyond_the_first_page(self):
        issued = _record('B26-1000')
        accessory = {**_record('B26-1001'), 'PERMITSUBTYPE': 'ACCESSORY DWELLING'}
        skipped = [{**_record(f'B26-{number}'), 'PERMITTYPE': 'RESIDENTIAL MECHANICAL'}
                   for number in range(1002, 1020)]
        later = _record('B26-1020')
        rows = [issued, accessory, *skipped, later]
        session = Mock()
        session.request.side_effect = [
            _Response(302, Location='https://sso.csqrcloud.com/pas/connect/authorize'),
            _Response(200, _html().encode(), **{'Content-Type': 'text/html; charset=utf-8'}),
            _Response(200, _html(len(rows), rows[:20]).encode(), **{'Content-Type': 'text/html'}),
            _Response(200, _export(rows), **{'Content-Type': 'text/csv'}),
        ]
        result = pasco.PascoPermitCollector().collect(session, today=TODAY)
        requests = session.request.call_args_list
        self.assertEqual([(call.args[0], call.args[1]) for call in requests],
                         [('GET', pasco.ROBOTS), ('GET', pasco.SOURCE), ('POST', pasco.SOURCE), ('POST', pasco.SOURCE)])
        self.assertTrue(all(call.kwargs['allow_redirects'] is False for call in requests))
        self.assertEqual([call.kwargs['data']['__EVENTTARGET'] for call in requests[2:]], [pasco.SEARCH, pasco.EXPORT])
        self.assertEqual(requests[2].kwargs['data']['ctl00$cplMain$txtSearchString'], '11/22/2026')
        self.assertEqual(result.observed_count, 21)
        self.assertEqual(result.observed_dates, ['2026-11-25'])
        self.assertEqual([p.key for p in result.permits], ['WA|pasco|b26-1000', 'WA|pasco|b26-1020'])
        for permit in result.permits:
            self.assertEqual(classify_permit(permit).classification, 'SINGLE_FAMILY')
            self.assertEqual((permit.issued_date, permit.status, permit.valuation),
                             ('2026-11-25', 'Issued', 123456.0))
            self.assertEqual(permit.contractor, 'EXAMPLE HOMES')
            self.assertIsNone(permit.owner)

    def test_finaled_and_non_primary_rows_remain_observations_only(self):
        finaled = {**_record('B26-1000'), 'STATUS': 'FINALED', 'FINALED': '11/26/2026'}
        rows = [finaled, {**_record('B26-1001'), 'PERMITSUBTYPE': 'ACCESSORY DWELLING'},
                {**_record('B26-1002'), 'PERMITTYPE': 'COMMERCIAL', 'PERMITSUBTYPE': 'MAJOR ALTER/REPAIR'}]
        form = pasco._SearchForm(_html(len(rows), rows))
        permits, dates = pasco._parse_export(_export(rows), form, START, TODAY, form.total())
        self.assertEqual(permits, [])
        self.assertEqual(dates, ['2026-11-25'])

    def test_export_must_match_count_visible_ids_and_issue_window(self):
        row = _record('B26-1000')
        for records, total, error in (
            ([row], 2, 'reconcile'),
            ([_record('B26-2000')], 1, 'reconcile'),
            ([{**row, 'ISSUED': '11/21/2026'}], 1, 'outside'),
            ([row, row], 2, 'duplicate'),
        ):
            with self.subTest(error=error):
                form = pasco._SearchForm(_html(total, [row]))
                with self.assertRaisesRegex(ValueError, error):
                    pasco._parse_export(_export(records), form, START, TODAY, form.total())

    def test_robot_disallow_stops_before_public_search(self):
        session = Mock()
        session.request.return_value = _Response(200, b'User-agent: *\nDisallow: /community-etrakit/')
        with self.assertRaisesRegex(ValueError, 'policy disallows'):
            pasco.PascoPermitCollector().collect(session, today=TODAY)
        self.assertEqual([call.args[1] for call in session.request.call_args_list], [pasco.ROBOTS])

    def test_empty_or_changed_results_need_an_official_count(self):
        with self.assertRaisesRegex(ValueError, 'result total'):
            pasco._SearchForm(_html()).total()
        self.assertEqual(pasco._SearchForm(_html(0)).total(), 0)


if __name__ == '__main__':
    unittest.main()
