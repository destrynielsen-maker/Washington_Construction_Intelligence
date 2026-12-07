from datetime import date, datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
import csv
import json
import shutil
import sys
import unittest
from unittest.mock import patch

import requests

from washington_permits import pipeline
from washington_permits.classify import classify_permit
from washington_permits.collectors import tacoma
from washington_permits.storage import load_permits


RECENT = {
    'BLDRN26-0345': ('2026-11-16', 'SINGLE_FAMILY', 1),
    'BLDRN26-0313': ('2026-11-16', 'SINGLE_FAMILY', 1),
    'BLDCN25-0047': ('2026-11-23', 'MULTIFAMILY', 98),
}
OLDER = {'BLDRN26-0111': '2026-06-30', 'BLDRN26-0112': '2026-06-30'}
EXCLUDED = {'BLDRN26-0022', 'BLDRN26-0309', 'BLDRN25-0192', 'BLDRN26-0183'}
EARLY_FIRST, EARLY_LAST = date(2026, 6, 29), date(2026, 7, 2)
RECENT_FIRST, RECENT_LAST = date(2026, 11, 16), date(2026, 11, 29)
LATEST_FIRST, LATEST_LAST = date(2026, 11, 30), date(2026, 12, 6)


def epoch(day):
    return int(datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp()) * 1000


def fixture(**changes):
    return {
        'OBJECTID': 1, 'permit_number': 'BLDRN26-0345', 'permit_group': 'Permits',
        'permit_type': 'Building', 'permit_subtype': 'Residential', 'permit_category': 'New Building',
        'current_status': 'Permit Issued', 'application_date': epoch('2026-09-28'),
        'issued_date': epoch('2026-11-16'), 'address_line_1': '100 Example Ave',
        'address_line_2': 'TACOMA,WA 98401', 'description': 'Build a new single family home with attached garage.',
        'housing_units': 1, 'valuation': 300_000,
        'link': 'https://aca-prod.accela.com/TACOMA/urlrouting.ashx?module=Permits&amp;agencyCode=TACOMA',
        **changes,
    }


class TacomaSourceTests(unittest.TestCase):
    def test_new_primary_classification_and_accessory_exclusions(self):
        issued = date(2026, 11, 16)
        positive = tacoma._to_permit(fixture(), issued)
        self.assertEqual(classify_permit(positive).classification, 'SINGLE_FAMILY')
        self.assertEqual(positive.raw['official_application_date'], '2026-09-28')
        self.assertEqual(positive.issued_date, issued.isoformat())
        self.assertIsNone(positive.contractor)
        multiple = tacoma._to_permit(fixture(
            permit_number='BLDCN25-0047', permit_subtype='Commercial',
            description='New 98-unit multifamily building with commercial ground floor', housing_units=98,
        ), issued)
        self.assertEqual((classify_permit(multiple).classification, multiple.units), ('MULTIFAMILY', 98))
        for row in (fixture(description='Construct an ADU duplex at SFD', housing_units=2),
                    fixture(description='Build a detached garage at existing SFD', housing_units=0),
                    fixture(current_status='Ready to Issue')):
            self.assertIsNone(tacoma._to_permit(row, issued))
        with self.assertRaisesRegex(ValueError, 'lacks verified issuer'):
            tacoma._to_permit(fixture(address_line_2='UNINCORPORATED PIERCE COUNTY, WA 98401'), issued)

    def test_count_and_batches_cannot_drop_permits(self):
        case = fixture()
        parts = [
            {'count': 1},
            {'objectIdFieldName': 'OBJECTID', 'objectIds': [1]},
            {'features': []},
        ]
        with patch.object(tacoma, '_json', side_effect=parts), self.assertRaisesRegex(ValueError, 'does not reconcile'):
            tacoma.query_window(object(), RECENT_FIRST, RECENT_LAST)
        duplicate = {'objectIdFieldName': 'OBJECTID', 'objectIds': [1, 1]}
        with patch.object(tacoma, '_json', side_effect=[{'count': 2}, duplicate]), self.assertRaisesRegex(
            ValueError, 'count and object IDs disagree',
        ):
            tacoma.query_window(object(), RECENT_FIRST, RECENT_LAST)
        parts[-1] = {'features': [{'attributes': {**case, 'issued_date': epoch('2026-11-20') + 60_000}}]}
        with patch.object(tacoma, '_json', side_effect=parts), self.assertRaisesRegex(
            ValueError, 'unrecognized source calendar date',
        ):
            tacoma.query_window(object(), RECENT_FIRST, RECENT_LAST)


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.words = []

    def handle_data(self, data):
        if word := ' '.join(data.split()):
            self.words.append(word)


def verify_evidence(session, permit):
    response = session.get(permit.source_url, timeout=25)
    response.raise_for_status()
    assert response.url.startswith(tacoma.QUERY + '?')
    content = VisibleText()
    content.feed(response.text)
    words = content.words
    assert '# results: 1' in words
    assert words[words.index('permit_number:') + 1] == permit.permit_number
    assert words[words.index('current_status:') + 1] == 'Permit Issued'
    issued = words[words.index('issued_date:') + 1].split()[0]
    assert datetime.strptime(issued, '%m/%d/%Y').date().isoformat() == permit.issued_date



def verify_isolated_publish(result):
    def identity(row):
        return '|'.join((row['state'], row['jurisdiction'].strip().lower(), row['permit_number'].strip().lower()))

    def published(folder):
        rows = json.loads((folder / 'data/permits.json').read_text(encoding='utf-8'))['permits']
        return {identity(row): row['issued_date'] for row in rows}

    def feeds(folder):
        return {file.name: {item.findtext('guid'): item.findtext('pubDate')
                            for item in ElementTree.parse(file).findall('./channel/item')}
                for file in (folder / 'feeds').glob('*.xml')}

    original = Path('public')
    before = published(original)
    rss_before = feeds(original)
    permits = {p.key: p.issued_date for p in result.permits}

    with TemporaryDirectory() as temp:
        root = Path(temp)
        shutil.copytree('data', root / 'data')
        shutil.copytree(original, root / 'public')
        store = root / 'data/permits.json'
        history = {key: p.issued_date for key, p in load_permits(store).items()}
        output = root / 'public'
        with patch.object(pipeline, 'COLLECTORS', [tacoma.TacomaCollector()]), patch.object(
            tacoma.TacomaCollector, 'collect', return_value=result,
        ):
            pipeline.run(root)
        current = published(output)
        assert current == {**before, **permits}
        assert {key: p.issued_date for key, p in load_permits(store).items()} == {**history, **permits}
        with (output / 'data/permits.csv').open(encoding='utf-8', newline='') as stream:
            assert {row['key']: row['issued_date'] for row in csv.DictReader(stream)} == current
        assert all((output / file).read_bytes() == (original / file).read_bytes()
                   for file in ('planning.html', 'data/sepa-planning.json', 'data/sepa-planning.csv'))
        current_feeds = feeds(output)
        assert len(rss_before) == 5 and current_feeds.keys() == rss_before.keys()
        for name, prior in rss_before.items():
            added = current_feeds[name]
            assert set(added) <= current.keys() and set(prior) <= current.keys()
            assert all(added[key] == prior[key] for key in added.keys() & prior.keys())
        scout = json.loads((output / 'data/scout-tacoma.json').read_text(encoding='utf-8'))['permits']
        assert {row['key']: row['issued_date'] for row in scout} == permits
        print(json.dumps({'retained_public_ids': len(before), 'retained_history_ids': len(history),
                         'qualified_statewide_additions': len(permits), 'feeds_preserved': len(current_feeds),
                         'sepa_preserved': True, 'production_writes': 0}))


def hosted_tacoma():
    with requests.Session() as guest:
        tacoma._validate_layer(tacoma._json(guest, tacoma.LAYER))
        with patch.object(tacoma, 'CHUNK_SIZE', 2):
            historic, older = tacoma.query_window(guest, EARLY_FIRST, EARLY_LAST)
            recent, newer = tacoma.query_window(guest, RECENT_FIRST, RECENT_LAST)
            latest, excluded = tacoma.query_window(guest, LATEST_FIRST, LATEST_LAST)
        assert len(historic) == len(recent) == 4 and len(latest) == 3
        assert {p.permit_number: p.issued_date for p in older} == OLDER
        assert not excluded and set(latest) <= EXCLUDED and 'BLDRN26-0022' in recent
        verified = {p.permit_number: (p.issued_date, classify_permit(p).classification, p.units) for p in newer}
        assert verified == RECENT
        for permit in [older[0], *newer]:
            verify_evidence(guest, permit)
            print(permit.permit_number, permit.issued_date, permit.source_url)
    result = tacoma.TacomaCollector().collect(today=LATEST_LAST)
    assert result.observed_count == 7 and result.observed_dates[-1] == '2026-12-03'
    assert {p.permit_number: (p.issued_date, classify_permit(p).classification, p.units)
            for p in result.permits} == RECENT
    assert not EXCLUDED.intersection(p.permit_number for p in result.permits)
    print(json.dumps({'count': result.observed_count, 'qualifying': verified, 'note': result.note}))
    verify_isolated_publish(result)


if __name__ == '__main__':
    if sys.argv[1:] == ['--hosted-tacoma']:
        hosted_tacoma()
    else:
        unittest.main()
