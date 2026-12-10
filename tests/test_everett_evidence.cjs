const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const context = {window: {}};
vm.runInNewContext(fs.readFileSync('public/assets/dashboard-state.js', 'utf8'), context);
const evidence = context.window.PermitDashboardConfig.evidence;
const record = {jurisdiction: 'City of Everett', permit_number: 'B2609-037', raw: {source_item_id: '3w3u-656c'}};
const exact = new URL('https://data.everettwa.gov/resource/3w3u-656c.json?permitno=B2609-037');
exact.searchParams.set('$select', 'permitno,issueddate,applieddate,approveddate,siteaddress,permittype,permitsubtype');

test('opens only the exact City-hosted official permit and issuance fields', () => {
  assert.equal(evidence(exact, record), exact.href);
  for (const href of [exact.href.replace('B2609-037', 'B2604-093'), exact.href + '&permitno=B2609-037',
    exact.href.replace('.json', '.csv'), exact.href + '#fragment', exact.href.replace('https:', 'http:'),
    exact.href.replace('data.everettwa.gov', 'data.everettwa.gov.invalid'), exact.href.replace('https://', 'https://fake@'),
    exact.href.replace('permitsubtype', 'ownername')]) assert.equal(evidence(new URL(href), record), '');
  assert.equal(evidence(exact, {...record, jurisdiction: 'Snohomish County'}), '');
  assert.equal(evidence(exact, {...record, raw: {source_item_id: 'last'}}), '');
});
