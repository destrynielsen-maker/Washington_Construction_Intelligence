const assert = require('node:assert/strict');
const { test } = require('node:test');

global.window = {};
require('../public/assets/dashboard-state.js');

const config = window.PermitDashboardConfig;
const workbook = 'https://www.cityofvancouver.us/wp-content/uploads/2026/11/2026-11-16.xlsx';
const permit = {
  jurisdiction: 'Vancouver',
  raw: { source_sheet: 'Building Permits Processed for', source_row: 3 }
};

test('points directly to the official workbook for a verified permit row', () => {
  assert.equal(config.evidence(new URL(workbook), permit), workbook);
});

test('declines unrelated workbook links and unverified rows', () => {
  for (const url of [
    workbook.replace('www.cityofvancouver.us', 'example.invalid'),
    workbook.replace('.xlsx', '.pdf'),
    workbook + '?example=1',
    workbook.replace('https:', 'http:'),
  ]) {
    assert.equal(config.evidence(new URL(url), permit), '');
  }
  assert.equal(config.evidence(new URL(workbook), {...permit, raw:{...permit.raw, source_row:1}}), '');
  assert.equal(config.evidence(new URL(workbook), {...permit, jurisdiction:'Camas'}), '');
});
