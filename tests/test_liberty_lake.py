from datetime import date, datetime, timezone
import json
import unittest
from unittest.mock import Mock

from washington_permits.classify import classify_permit
from washington_permits.collectors import liberty_lake as ll


TODAY = date(2026, 11, 28)
CURRENT_ID = 'c2d45c42555148deaf4aa6c88fa4b5d5'
PRIOR_ID = '825f174fc3f7493eab9c9c31c423eccd'
TENANT = ll.SERVICE_HOST + '/sAiTgWHcD4FbRdCu/arcgis/rest/services/'
CURRENT = TENANT + 'Permits_Issued_to_Date__01_01_2026_-_03_31_2026/FeatureServer'
PRIOR = TENANT + 'Permits_Issued_Public2025/FeatureServer'


def _item(url, item_id, title):
    return dict(title=title, url=url, id=item_id, owner=ll.PUBLISHER, type='Feature Service',
                access='public', licenseInfo='')


def _index(current=None):
    prior = _item(PRIOR, PRIOR_ID, 'Permits Issued to Date: 01/01/2025 - 12/31/2025')
    return dict(total=2, nextStart=-1, results=[prior, current or _item(
        CURRENT, CURRENT_ID, 'Permits Issued to Date: 01-01-2026 - 10-31-2026')])


def _schema():
    return dict(serviceItemId=CURRENT_ID, copyrightText='', objectIdField='FID', capabilities='Query',
                maxRecordCount=2000, dateFieldsTimeReference=dict(timeZoneIANA='Etc/UTC', respectsDaylightSaving=False),
                fields=[dict(name=name, type=kind) for name, kind in ll.FIELDS.items()])


def _feature(fid, scope, stamp, units=0):
    permit_type, subtype, work, use = scope
    epoch = int(datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc).timestamp() * 1000)
    return dict(attributes=dict(FID=fid, PERMIT_NUM=f'BLD2026-{fid:04}', Date_Issued=epoch,
        SEL_PERMITTYPE=permit_type, SEL_SUBTYPE=subtype, SEL_TYPEOFWORK=work, SEL_BLDGUSE=use,
        NUM_UNITS=units, Primary_Address='10 Example St', Total_Valuation=100000))


class _Response:
    def __init__(self, body=None, *, status=200, media='application/json'):
        self.status_code, self.headers = status, {'Content-Type': media}
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, chunk_size):
        yield self.body


def _session(rows, *, ids=(1, 2, 3), count=3, service_status=403, **feature_flags):
    session = Mock()
    session.get.side_effect = [
        _Response(b'User-agent: *\n', media='text/plain'), _Response(_index()),
        _Response(status=service_status), _Response(_schema()),
        _Response(dict(count=count)), _Response(dict(objectIdFieldName='FID', objectIds=ids)),
        _Response(dict(objectIdFieldName='FID', features=rows, **feature_flags)),
    ]
    return session


class LibertyLakeTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            _feature(1, ll.SINGLE_FAMILY, '2026-09-29T07:00:00', 1),
            _feature(2, ll.COMMERCIAL, '2026-10-23T07:00:00'),
            _feature(3, ('Commercial', 'Other', 'New', 'Commercial'), '2026-10-30T07:00:00'),
        ]

    def test_full_collection_checks_ids_and_keeps_only_explicit_new_buildings(self):
        session = _session(self.rows)
        result = ll.LibertyLakePermitCollector().collect(session, today=TODAY)
        self.assertEqual((result.source, result.observed_count), ('Liberty Lake', 3))
        self.assertEqual(result.observed_dates, ['2026-09-29', '2026-10-23', '2026-10-30'])
        self.assertEqual(result.source_url, ll.ITEM + CURRENT_ID)
        self.assertIn('2026-10-31', result.note)
        self.assertEqual([classify_permit(p).classification for p in result.permits], ['SINGLE_FAMILY', 'COMMERCIAL'])
        self.assertEqual([p.key for p in result.permits], ['WA|liberty lake|bld2026-0001', 'WA|liberty lake|bld2026-0002'])
        for permit in result.permits:
            self.assertIsNone(permit.owner)
            self.assertIsNone(permit.contractor)
            self.assertEqual(permit.status, 'Issued')
        self.assertEqual(session.get.call_count, 7)
        self.assertTrue(all(not call.kwargs['allow_redirects'] for call in session.get.call_args_list))
        for call in session.get.call_args_list[-3:]:
            self.assertEqual(call.args[0], CURRENT + '/0/query')
            self.assertEqual(call.kwargs['params']['where'],
                             "Date_Issued >= DATE '2026-09-01' AND Date_Issued < DATE '2026-11-01'")
        self.assertEqual(set(session.get.call_args.kwargs['params']['outFields'].split(',')), set(ll.FIELDS))

    def test_count_identity_or_truncation_fails_closed(self):
        for rows, options, reason in (
            (self.rows, {'count': 4}, 'count and object IDs'),
            (self.rows, {'ids': (1, 1, 3)}, 'count and object IDs'),
            (self.rows, {'ids': (1, 2, 9)}, 'identity'),
            (self.rows, {'exceededTransferLimit': True}, 'published count'),
            (self.rows[:2], {}, 'published count'),
        ):
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(ValueError, reason):
                    ll.LibertyLakePermitCollector().collect(_session(rows, **options), today=TODAY)

    def test_future_dates_and_unrecognized_timestamps_fail_closed(self):
        for stamp, reason in (('2026-11-01T07:00:00', 'outside'), ('2026-10-30T00:00:00', 'timestamp')):
            with self.subTest(stamp=stamp):
                changed = _feature(3, ll.COMMERCIAL, stamp)
                with self.assertRaisesRegex(ValueError, reason):
                    ll.LibertyLakePermitCollector().collect(_session([*self.rows[:2], changed]), today=TODAY)

    def test_rollover_requires_publisher_december_and_keeps_both_periods(self):
        item = _item(CURRENT, CURRENT_ID, 'Permits Issued to Date: 01-01-2026 - 01-31-2026')
        reports = ll._publications(_index(item), TODAY)
        self.assertEqual([(report.url, start, end) for report, start, end in ll._windows(reports)], [
            (PRIOR, date(2025, 12, 1), date(2025, 12, 31)), (CURRENT, date(2026, 1, 1), date(2026, 1, 31)),
        ])
        with self.assertRaisesRegex(ValueError, 'prior December'):
            ll._windows({date(2026, 1, 31): reports[date(2026, 1, 31)]})
        self.assertEqual(ll._issue_date(1764576000000, date(2025, 12, 1), date(2025, 12, 31)), date(2025, 12, 1))

    def test_service_owner_terms_and_exact_origin_are_verified(self):
        item = _index()['results'][-1]
        for candidate in ({**item, 'url': CURRENT + '?outside=true'}, {**item, 'licenseInfo': 'Restricted'},
                          {**item, 'url': CURRENT.replace('sAiTgWHcD4FbRdCu', 'otherOrg')}):
            with self.assertRaisesRegex(ValueError, 'issuer, public access or terms'):
                ll._publications(_index(candidate), TODAY)

    def test_publisher_disallow_or_service_redirect_prevents_collection(self):
        session = Mock()
        session.get.return_value = _Response(b'User-agent: *\nDisallow: /sharing/\n', media='text/plain')
        with self.assertRaisesRegex(ValueError, 'disallow'):
            ll.LibertyLakePermitCollector().collect(session, today=TODAY)
        self.assertEqual(session.get.call_count, 1)
        session = _session(self.rows)
        session.get.side_effect = [
            _Response(b'User-agent: *\n', media='text/plain'), _Response(_index()),
            _Response(status=403), _Response(status=302),
        ]
        with self.assertRaisesRegex(ValueError, 'HTTP 302'):
            ll.LibertyLakePermitCollector().collect(session, today=TODAY)
        self.assertEqual(session.get.call_count, 4)


if __name__ == '__main__':
    unittest.main()
