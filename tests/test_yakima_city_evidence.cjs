const assert = require('node:assert/strict');
const { test } = require('node:test');

global.window = {};
require('../public/assets/dashboard-state.js');

const config = window.PermitDashboardConfig;
const address = 'https://gis.yakimawa.gov/arcgis/rest/services/Planning/BuildingPermits/FeatureServer/0/query';
const official = new URL(address);
official.search = new URLSearchParams({
  f: 'pjson', where: "PermitID = 'B261070'", returnGeometry: 'false',
  outFields: 'PermitID,IssuedOnDate,PermitStatus,SiteStreet'
});
const permit = {
  jurisdiction: 'City of Yakima', permit_number: 'B261070',
  raw: { source_item_id: '6104409637724e28955cf08114ba4bc3' }
};

test('shows the exact City record as evidence', () => {
  assert.equal(config.evidence(official, permit), official.href);
});

test('declines another jurisdiction, ID, host, or query', () => {
  assert.equal(config.evidence(official, {...permit, jurisdiction: 'Yakima County'}), '');
  assert.equal(config.evidence(official, {...permit, permit_number: 'B260758'}), '');
  assert.equal(config.evidence(new URL(official.href.replace('gis.yakimawa.gov', 'example.invalid')), permit), '');
  assert.equal(config.evidence(new URL(official.href + '&where=1%3D1'), permit), '');
});
