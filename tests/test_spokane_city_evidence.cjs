const assert = require('node:assert/strict');
const { test } = require('node:test');

global.window = {};
require('../public/assets/dashboard-state.js');

const config = window.PermitDashboardConfig;
const report = 'https://static.spokanecity.org/documents/business/statistics/daily-activity-report/2026/daily-activity-report-2026-11-23.pdf';
const permit = {
  jurisdiction: 'City of Spokane', source_name: 'City of Spokane Daily Activity Report',
  permit_number: 'B2604501BLDC', raw: { source_page: 1 }
};

test('recognizes both known Spokane City building permit evidence pages', () => {
  assert.equal(config.evidence(new URL(report + '#page=1'), permit), report + '#page=1');
  const detached = {...permit, permit_number: 'B2617673BLDR', raw: {source_page: 21, source_detail_page: 22}};
  assert.equal(config.evidence(new URL(report + '#page=21'), detached), report + '#page=21');
  assert.equal(config.evidence(new URL(report + '#page=22'), detached), '');
});

test('rejects addresses outside the exact official Spokane report route', () => {
  for (const url of [
    report.replace('https:', 'http:'),
    report.replace('static.spokanecity.org', 'my.spokanecity.org'),
    report.replace('static.spokanecity.org', 'static.spokanecity.org.example.invalid'),
    report.replace('static.spokanecity.org', 'static.spokanecity.org:444'),
    report.replace('https://', 'https://user@'),
    report.replace('/2026/', '/2025/'),
    report.replace('/daily-activity-report/2026/', '/related-reports/2026/'),
    report.replace('.pdf', '.html'),
    report + '?download=1',
  ]) {
    assert.equal(config.evidence(new URL(url + '#page=1'), permit), '', url);
  }
});

test('requires a City building row with the same verified source page', () => {
  for (const hash of ['', '#page=0', '#page=2', '#page=01', '#page=1&zoom=100']) {
    assert.equal(config.evidence(new URL(report + hash), permit), '', hash);
  }
  for (const row of [
    {...permit, jurisdiction: 'Spokane County'},
    {...permit, source_name: 'A different report'},
    {...permit, permit_number: 'B2604501MISC'},
    {...permit, raw: {source_page: '1'}},
  ]) {
    assert.equal(config.evidence(new URL(report + '#page=1'), row), '');
  }
});
