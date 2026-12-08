const assert = require('node:assert/strict');
const { test } = require('node:test');

global.window = {};
require('../public/assets/dashboard-state.js');

const config = window.PermitDashboardConfig;
const record = {jurisdiction: 'Pierce County', permit_number: '1070734', raw: {source_item_id: 'nhnt-v7ka'}};
const evidence = new URL('https://open.piercecountywa.gov/resource/nhnt-v7ka.json');
evidence.searchParams.set('applicationnumber', record.permit_number);
evidence.searchParams.set('$select', 'applicationnumber,issueddate,siteaddress,applicationstatus,applicationtype,worktype,buildingtype,housingtype,dwellingunits,workdescription');

test('shows the exact public Pierce County permit record', () => {
  assert.equal(config.evidence(evidence, record), evidence.href);
});

test('declines mismatched issuers, permit IDs and enlarged public record queries', () => {
  for (const row of [
    {...record, jurisdiction: 'Tacoma'},
    {...record, permit_number: '1077712'},
    {...record, raw: {source_item_id: 'other'}},
  ]) {
    assert.equal(config.evidence(evidence, row), '');
  }
  for (const wrong of [
    evidence.href.replace('https:', 'http:'),
    evidence.href.replace('open.piercecountywa.gov', 'other.example'),
    evidence.href.replace('open.piercecountywa.gov', 'open.piercecountywa.gov:444'),
    evidence.href.replace('nhnt-v7ka', 'other'),
    evidence.href + '&applicationnumber=1234',
    evidence.href + '%2Cprojectname',
  ]) {
    assert.equal(config.evidence(new URL(wrong), record), '');
  }
});
