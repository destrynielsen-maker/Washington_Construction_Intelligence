const assert = require('node:assert/strict');
const {test} = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const publicDir = path.join(root, 'public');
const appFile = fs.existsSync(path.join(publicDir, 'assets/oregon-dashboard.js'))
  ? 'oregon-dashboard.js' : 'issued-dashboard-v1.js';
const published = JSON.parse(fs.readFileSync(path.join(publicDir, 'data/permits.json'), 'utf8'));
const sources = JSON.parse(fs.readFileSync(path.join(publicDir, 'data/sources.json'), 'utf8'));
const stateCode = published.permits[0].state;

class Node {
  constructor() {
    this.value = ''; this.textContent = ''; this.innerHTML = ''; this.options = [];
    this.hidden = false; this.disabled = false; this.type = ''; this.listeners = new Map();
  }
  addEventListener(type, listener) { this.listeners.set(type, listener); }
  add(option) { this.options.push(option); }
  setAttribute(name, value) { this[name] = value; }
  removeAttribute(name) { delete this[name]; }
  querySelector() { return this.span ||= new Node(); }
  fire(type = 'change') { this.listeners.get(type)?.({target: this}); }
}

async function dashboard(permits) {
  const html = fs.readFileSync(path.join(publicDir, 'index.html'), 'utf8');
  const ids = new Map([...html.matchAll(/\bid="([^"]+)"/g)].map(match => [match[1], new Node()]));
  for (const match of html.matchAll(/<select\b[^>]*id="([^"]+)"[^>]*>([\s\S]*?)<\/select>/g)) {
    const node = ids.get(match[1]);
    for (const option of match[2].matchAll(/<option value="([^"]*)"([^>]*)>([^<]*)<\/option>/g)) {
      node.add({value: option[1], text: option[3]});
      if (node.options.length === 1 || /selected/.test(option[2])) node.value = option[1];
    }
  }
  for (const input of html.matchAll(/<input\b[^>]*id="([^"]+)"[^>]*type="([^"]+)"[^>]*>/g)) ids.get(input[1]).type = input[2];
  const sortButtons = [...html.matchAll(/<button[^>]*data-sort="([^"]+)"[^>]*>/g)].map(match => {
    const button = new Node(); button.dataset = {sort: match[1]}; button.parentElement = new Node(); return button;
  });
  const results = new Node(), pager = new Node();
  let resolver, csv;
  const geo = {setRecords() {}, matches: () => true, clear() {}};
  const NativeDate = Date;
  class FixedDate extends NativeDate {
    constructor(...args) { super(...(args.length ? args : ['2026-12-12T12:00:00Z'])); }
    static now() { return NativeDate.parse('2026-12-12T12:00:00Z'); }
  }
  const context = {
    URL, Intl, Map, Set, Date: FixedDate,
    document: {
      getElementById(id) { assert.ok(ids.has(id), 'missing DOM control ' + id); return ids.get(id); },
      querySelectorAll() { return sortButtons; },
      querySelector(selector) { return selector === '.permit-results' ? results : pager; }
    },
    Option: function(text, value) { this.text = text; this.value = value; },
    PermitGeography: {mount: () => geo},
    fetch: async target => ({ok: true, json: async () => target.includes('permits.json')
      ? {generated_at: '2026-12-12T12:00:00Z', permits} : sources})
  };
  context.window = context;
  vm.createContext(context);
  const run = filename => vm.runInContext(fs.readFileSync(path.join(publicDir, 'assets', filename), 'utf8'), context, {filename});
  run('permit-ui-v1.js');
  context.PermitUI = {...context.PermitUI,
    installDetails(fn) { resolver = fn; },
    downloadCsv(filename, headers, rows) { csv = {filename, headers, rows}; }
  };
  if (appFile !== 'oregon-dashboard.js') run('dashboard-state.js');
  run(appFile);
  await new Promise(setImmediate);
  assert.equal(typeof resolver, 'function', 'dashboard finished initialization');
  return {get: id => ids.get(id), detail: key => resolver(key), csv: () => csv,
    click: id => ids.get(id).fire('click'),
    change(id, value) { ids.get(id).value = value; ids.get(id).fire(); },
    input(id, value) { ids.get(id).value = value; ids.get(id).fire('input'); }};
}

const fixture = (number, extra = {}) => ({state: stateCode, jurisdiction: 'Fixture City',
  permit_number: number, issued_date: '2026-12-01', classification: 'SINGLE_FAMILY', score: 50,
  address: 'Fixture jobsite', project_name: 'Fixture project', source_url: '', source_name: 'Fixture source',
  permit_type: 'New building', raw: {nested: {zero: 0, flag: false, missing: null}}, ...extra});
const rowCount = app => (app.get('rows').innerHTML.match(/<tr data-permit-key=/g) || []).length;
const key = p => [p.state, p.jurisdiction.trim().toLowerCase(),
  (p.jurisdiction === 'Boulder' ? p.raw.official_permit_id : p.permit_number).trim().toLowerCase()].join('|');
const many = () => [...Array.from({length: 121}, (_, i) => fixture('FIX-' + i)),
  fixture('FIX-OLD', {issued_date: '2026-10-01'}),
  fixture('FIX-LOW', {score: 5, classification: 'RESIDENTIAL'})];

test('published, matching, visible rows and CSV reconcile across pagination and Show all', async () => {
  const app = await dashboard(many());
  assert.equal(app.get('total').textContent, '123');
  assert.equal(app.get('count').textContent, '121 matching permits of 123 published');
  assert.equal(rowCount(app), 50);
  assert.match(app.get('shownStatus').textContent, /Showing 1–50 of 121/);
  app.click('nextPage');
  assert.equal(rowCount(app), 50);
  assert.match(app.get('shownStatus').textContent, /Showing 51–100 of 121/);
  app.click('nextPage');
  assert.equal(rowCount(app), 21);
  app.click('exportCsv');
  assert.equal(app.csv().rows.length, 121);
  const numberColumn = app.csv().headers.indexOf('permit_number');
  assert.equal(new Set(app.csv().rows.map(row => row[numberColumn])).size, 121);
  app.click('showAll');
  assert.equal(app.get('count').textContent, '123 matching permits of 123 published');
  assert.equal(app.get('days').value, '0');
  assert.equal(app.get('minScore').value, '0');
  assert.equal(rowCount(app), 50);
  app.click('exportCsv');
  assert.equal(app.csv().rows.length, 123);
  assert.equal(app.get('additionalTypesCard').hidden, false);
  assert.match(app.get('additionalTypes').textContent, /Residential \(type unspecified\): 1/);
  assert.ok(app.get('classification').options.some(option => option.value === 'RESIDENTIAL'));
  app.change('classification', 'RESIDENTIAL');
  assert.equal(app.get('count').textContent, '1 matching permits of 123 published');
  assert.match(app.get('rows').innerHTML, /FIX-LOW/);
});

test('custom From or Through dates replace the rolling preset and reset restores defaults', async () => {
  const app = await dashboard(many());
  app.change('issuedFrom', '2026-09-01');
  app.change('issuedTo', '2026-10-31');
  assert.equal(app.get('days').value, '30');
  assert.equal(app.get('count').textContent, '1 matching permits of 123 published');
  assert.match(app.get('rows').innerHTML, /FIX-OLD/);
  assert.match(app.get('windowStatus').textContent, /^Custom dates:/);
  app.change('issuedFrom', '');
  assert.equal(app.get('count').textContent, '1 matching permits of 123 published');
  app.change('issuedFrom', '2026-12-12');
  assert.equal(rowCount(app), 0);
  assert.match(app.get('emptyState').textContent, /through date on or after/);
  app.click('reset');
  assert.equal(app.get('issuedFrom').value, '');
  assert.equal(app.get('issuedTo').value, '');
  assert.equal(app.get('minScore').value, '30');
  assert.equal(app.get('count').textContent, '121 matching permits of 123 published');
});

test('local detail identity distinguishes issuers and includes exactly the complete published record', async () => {
  const first = fixture('SAME-ID', {project_name: '<script>alert(1)</script>'});
  const second = fixture('SAME-ID', {jurisdiction: 'Other City', raw: {different: true}});
  const app = await dashboard([first, second]);
  assert.equal(app.detail(key(first)).collectedRecord, first);
  assert.equal(app.detail(key(second)).collectedRecord, second);
  assert.notEqual(key(first), key(second));
  assert.equal(app.detail('missing'), null);
  assert.ok(!app.get('rows').innerHTML.includes('<script>'));
  assert.match(app.get('rows').innerHTML, /data-action="view-details"/);
  assert.match(app.get('rows').innerHTML, /View details/);
});

test('permit number opens the matching official record and rejects a different permit at the same host', async () => {
  const issuer = {WA: 'Seattle', OR: 'Eugene', WY: 'Cody', CO: 'Westminster'}[stateCode];
  const native = published.permits.find(p => p.jurisdiction === issuer);
  assert.ok(native, 'official record fixture exists');
  const exact = {...native, issued_date: '2026-12-01', score: 50};
  const wrong = {...exact, permit_number: exact.permit_number + '-WRONG'};
  const app = await dashboard([exact, wrong]);
  assert.equal(app.detail(key(exact)).evidenceUrl, new URL(exact.source_url).href);
  assert.equal(app.detail(key(wrong)).evidenceUrl, '');
  assert.equal((app.get('rows').innerHTML.match(/data-action="official-record"/g) || []).length, 1);
  assert.equal((app.get('rows').innerHTML.match(/data-action="view-details"/g) || []).length, 2);
  const unrelated = {...exact, source_url: 'https://unrelated.invalid/report.pdf'};
  const untrusted = await dashboard([unrelated]);
  assert.equal(untrusted.detail(key(unrelated)).evidenceUrl, '');
  assert.notEqual(untrusted.detail(key(unrelated)).sourceUrl, unrelated.source_url);
  if (stateCode === 'OR') {
    // Portland's service OBJECTID and the publisher's native document ID are
    // different identifiers. Preserve the supplied native link, never synthesize it.
    const historical = published.permits.find(p => p.jurisdiction === 'Portland' &&
      new URL(p.source_url).pathname !== '/detail/permit/' + p.raw.object_id + '_did/');
    assert.ok(historical);
    const retained = await dashboard([historical]);
    assert.equal(retained.detail(key(historical)).evidenceUrl, historical.source_url);
  }
});

test('rolling reports and search results keep accurate fallback labels', async () => {
  const issuer = {WA: 'Kennewick', OR: 'Deschutes County', WY: 'Laramie County', CO: 'Aurora'}[stateCode];
  const native = published.permits.find(p => p.jurisdiction === issuer &&
    (stateCode !== 'WY' || /\.pdf$/i.test(new URL(p.source_url).pathname)));
  assert.ok(native, 'source fallback fixture exists');
  const original = {...native, issued_date: '2026-12-01', score: 50};
  const app = await dashboard([original]);
  const detail = app.detail(key(original));
  assert.equal(detail.evidenceUrl, '');
  assert.equal(detail.sourceLabel, {WA: 'Open latest report', OR: 'Open issued report results',
    WY: 'Open official report PDF', CO: 'Open source dataset'}[stateCode]);
  assert.ok(detail.linkNote);
  assert.ok(!app.get('rows').innerHTML.includes('data-action="official-record"'));
  assert.equal(detail.collectedRecord, original);
});
