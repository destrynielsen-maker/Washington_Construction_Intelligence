(() => {
  const config = window.PermitDashboardConfig;
  const element = id => document.getElementById(id);
  const sourceGeography = {"Seattle": ["Seattle", "King"], "Richland": ["Richland", "Benton"], "Pasco": ["Pasco", "Franklin"], "Kennewick": ["Kennewick", "Benton"], "City of Yakima": ["Yakima", "Yakima"], "Bellevue": ["Bellevue", "King"], "Redmond": ["Redmond", "King"], "Vancouver": ["Vancouver", "Clark"], "City of Everett": ["Everett", "Snohomish"], "Tacoma": ["Tacoma", "Pierce"], "Liberty Lake": ["Liberty Lake", "Spokane"], "Rockford": ["Rockford", "Spokane"], "Othello": ["Othello", "Adams"], "Moses Lake": ["Moses Lake", "Grant"], "Spokane County": [null, "Spokane"], "Benton County": [null, "Benton"], "Yakima County": [null, "Yakima"], "Okanogan County": [null, "Okanogan"], "Pierce County": [null, "Pierce"], "Grant County": [null, "Grant"], "Kittitas County": [null, "Kittitas"]};
  const postalCity = /,\s*([\p{L}][\p{L}\s.'-]*?),\s*(?:Washington|WA)(?:[,\s]+\d{5}(?:-\d{4})?)?\s*$/iu;
  function placeCounty(permit) {
    const supplied = permit.county || permit.raw?.county;
    const county = supplied === 'MULT' ? 'Multnomah'
      : supplied || sourceGeography[permit.jurisdiction]?.[1];
    return county && !/\bcounty$/i.test(county) ? county + ' County' : county;
  }
  function placeCity(permit) {
    return permit.city || permit.raw?.site_city || permit.raw?.reported_city ||
      sourceGeography[permit.jurisdiction]?.[0] || postalCity.exec(permit.address || '')?.[1];
  }
  const geography = PermitGeography.mount({
    countyHost: document.getElementById('countyGeography'),
    cityHost: document.getElementById('cityGeography'),
    getCounty: placeCounty,
    getCity: placeCity,
    getState: permit => permit.state || 'WA',
    onChange: render,
  });

  const filterIds = [
    'search', 'classification', 'jurisdiction', 'days', 'dateBasis', 'issuedFrom', 'issuedTo',
    'minScore', 'maxScore', 'minUnits', 'minValuation', 'maxValuation'
  ];
  const controls = Object.fromEntries(filterIds.map(id => [id, element(id)]));
  const sortButtons = [...document.querySelectorAll('th button[data-sort]')];
  const resultTable = document.querySelector('.permit-results');
  const pager = document.querySelector('.permit-pager');
  const mobileSort = element('mobileSort');
  const mobileDirection = element('mobileSortDirection');
  const pageSize = 50;
  const collator = new Intl.Collator('en-US', {numeric: true, sensitivity: 'base'});
  const currency = new Intl.NumberFormat('en-US', {
    style: 'currency', currency: 'USD', maximumFractionDigits: 0
  });
  const state = {
    records: [], byKey: new Map(), health: new Map(), matches: [], page: 0, sort: 'score',
    direction: 'desc', ready: false
  };
  const classLabels = {
    SINGLE_FAMILY: 'Single family', MULTIFAMILY: 'Multifamily', COMMERCIAL: 'Commercial'
  };
  const healthLabels = {
    healthy: 'Healthy', stale: 'Stale', warning: 'Warning', degraded: 'Degraded',
    error: 'Failed', no_data: 'No records returned'
  };
  const csvFields = [
    'key', 'state', 'jurisdiction', 'permit_number', 'record_kind', 'issued_date', 'classification', 'permit_type',
    'building_use', 'project_name', 'address', 'contractor', 'units', 'valuation', 'status',
    'source_name', 'source_url', 'date_basis', 'observed_issued_date', 'evidence_url', 'score',
    'official_permit_id', 'owner', 'source_notice'
  ];

  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    })[char]);
  }

  function safeUrl(value) {
    if (!value) return null;
    try {
      const parsed = new URL(value);
      return ['http:', 'https:'].includes(parsed.protocol) ? parsed : null;
    } catch {
      return null;
    }
  }

  function permitKey(permit) {
    const identifier = config.identity?.(permit) || permit.permit_number;
    return [permit.state, permit.jurisdiction.trim().toLowerCase(), identifier.trim().toLowerCase()].join('|');
  }

  function preparePermit(permit) {
    const raw = permit.raw || {};
    const dateBasis = !permit.issued_date ? '' : raw.issued_date_basis === 'first_observed_issued'
      ? 'observed' : 'official';
    const sourceUrl = safeUrl(permit.source_url);
    const searchText = [
      permit.address, permit.contractor, permit.owner, permit.project_name, permit.permit_number,
      permit.permit_type, permit.classification, classLabels[permit.classification],
      permit.jurisdiction, permit.building_use, config.identity?.(permit)
    ].join(' ').toLowerCase();
    return {
      ...permit, key: permitKey(permit), dateBasis, searchText,
      sourceLink: sourceUrl?.href || '', evidence: sourceUrl ? config.evidence(sourceUrl, permit) : ''
    };
  }

  function numberOrNull(value) {
    return value == null || value === '' ? null : Number(value);
  }

  function dateForDisplay(value) {
    if (!value) return 'Unavailable';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? 'Unavailable' : date.toLocaleString();
  }

  function dateWindow() {
    const rollingDays = Number(controls.days.value);
    let cutoff = '';
    if (rollingDays) {
      const date = new Date();
      date.setDate(date.getDate() - rollingDays);
      cutoff = date.toISOString().slice(0, 10);
    }
    return {
      from: cutoff > controls.issuedFrom.value ? cutoff : controls.issuedFrom.value,
      through: controls.issuedTo.value
    };
  }

  function dateWindowLabel(from, through, basis) {
    const period = from && through ? from + ' through ' + through : from ? 'Since ' + from
      : through ? 'Through ' + through : 'All dates';
    const evidence = basis === 'official' ? 'official issue dates'
      : basis === 'observed' ? 'first observed issued dates' : 'all date evidence';
    return period + ' · ' + evidence + ' · score ' + controls.minScore.value + '+';
  }

  function sortValue(permit, key) {
    switch (key) {
      case 'score': return numberOrNull(permit.score);
      case 'issued': return permit.issued_date || null;
      case 'type': return [permit.classification, permit.permit_type].join(' ');
      case 'jurisdiction': return permit.jurisdiction;
      case 'project': return [permit.project_name, permit.address].join(' ');
      case 'contractor': return permit.contractor || '';
      case 'owner': return permit.owner || '';
      case 'units': return numberOrNull(permit.units);
      case 'valuation': return numberOrNull(permit.valuation);
      default: return permit.permit_number;
    }
  }

  function comparePermits(first, second) {
    const a = sortValue(first, state.sort);
    const b = sortValue(second, state.sort);
    if (a == null) return b == null ? 0 : 1;
    if (b == null) return -1;
    const comparison = typeof a === 'number' && typeof b === 'number' ? a - b : collator.compare(a, b);
    return state.direction === 'asc' ? comparison : -comparison;
  }

  function selectedPermits(from, through, basis) {
    const search = controls.search.value.trim().toLowerCase();
    const classification = controls.classification.value;
    const jurisdiction = controls.jurisdiction.value;
    const minScore = Number(controls.minScore.value);
    const maxScore = numberOrNull(controls.maxScore.value);
    const minUnits = numberOrNull(controls.minUnits.value);
    const minValuation = numberOrNull(controls.minValuation.value);
    const maxValuation = numberOrNull(controls.maxValuation.value);
    return state.records.filter(permit => {
      if (!geography.matches(permit)) return false;
      const date = permit.issued_date || '';
      const score = Number(permit.score || 0);
      const units = numberOrNull(permit.units);
      const valuation = numberOrNull(permit.valuation);
      return (!search || permit.searchText.includes(search)) &&
        (!classification || permit.classification === classification) &&
        (!jurisdiction || permit.jurisdiction === jurisdiction) &&
        (!basis || permit.dateBasis === basis) &&
        (!from || date >= from) && (!through || Boolean(date) && date <= through) &&
        score >= minScore && (maxScore == null || score <= maxScore) &&
        (minUnits == null || units != null && units >= minUnits) &&
        (minValuation == null || valuation != null && valuation >= minValuation) &&
        (maxValuation == null || valuation != null && valuation <= maxValuation);
    }).sort(comparePermits);
  }

  function emptyMessage(from, through) {
    if (from && through && from > through) return 'Choose a through date on or after the effective start date.';
    const jurisdiction = controls.jurisdiction.value;
    const source = state.health.get(jurisdiction);
    if (source?.technical_status === 'error') {
      return 'No retained records match. The last collection failed for ' + jurisdiction + '.';
    }
    if (source?.status === 'no_data') {
      return 'No records match. The latest collection for ' + jurisdiction + ' returned no records.';
    }
    if (source?.status === 'stale') {
      return 'No records match. ' + jurisdiction + ' has stale published coverage.';
    }
    if (jurisdiction && !state.records.some(permit => permit.jurisdiction === jurisdiction)) {
      return 'No automated permit records are published for ' + jurisdiction + '.';
    }
    if (!state.records.length) return 'The published snapshot contains no qualifying permits.';
    return 'No published permits match these filters.';
  }

  function permitRow(permit) {
    const esc = escapeHtml;
    const href = esc(PermitUI.detailHref(permit.key));
    const project = permit.project_name || permit.address || permit.permit_number;
    const otherAddress = permit.address && permit.address !== project ? permit.address : '';
    const dateType = permit.dateBasis === 'observed' ? 'First observed issued'
      : permit.dateBasis === 'official' ? 'Issued' : 'Date unavailable';
    const date = permit.issued_date ? '<br><span>' + esc(permit.issued_date) + '</span>' : '';
    const evidence = permit.evidence ? '<br><a href="' + esc(permit.evidence) +
      '" target="_blank" rel="noopener noreferrer">Official evidence</a>' : '';
    const owner = config.showOwner ? '<td data-label="Owner"><span>' + esc(permit.owner || '—') + '</span></td>' : '';
    const confidence = config.showConfidence && permit.new_construction_confidence
      ? '<br><span class="muted">' + esc(permit.new_construction_confidence) + '</span>' : '';
    return `<tr data-permit-key="${esc(permit.key)}">
      <td data-label="Project"><span><a href="${href}"><strong>${esc(project)}</strong></a>${otherAddress
        ? '<br><span class="muted">' + esc(otherAddress) + '</span>' : ''}</span></td>
      <td data-label="Jurisdiction"><span>${esc(permit.jurisdiction)}</span></td>
      <td data-label="Permit"><span><a href="${href}">${esc(permit.permit_number)}</a>${evidence}${confidence}</span></td>
      <td data-label="Milestone"><span>${dateType}${date}</span></td>
      ${owner}
      <td data-label="Contractor"><span>${esc(permit.contractor || '—')}</span></td>
      <td data-label="Type"><span><span class="badge">${esc(classLabels[permit.classification] || permit.classification)}</span>
        <br><span class="muted">${esc(permit.permit_type)}</span></span></td>
      <td data-label="Units"><span>${esc(permit.units ?? '—')}</span></td>
      <td data-label="Valuation"><span>${permit.valuation == null ? '—' : currency.format(permit.valuation)}</span></td>
      <td data-label="Score"><strong>${esc(permit.score ?? '—')}</strong></td>
    </tr>`;
  }

  function renderPage() {
    const total = state.matches.length;
    const start = state.page * pageSize;
    const end = Math.min(start + pageSize, total);
    element('rows').innerHTML = state.matches.slice(start, end).map(permitRow).join('');
    resultTable.hidden = !total;
    pager.hidden = total <= pageSize;
    element('previousPage').disabled = state.page === 0;
    element('nextPage').disabled = end >= total;
    element('pageStatus').textContent = total
      ? (start + 1).toLocaleString() + '–' + end.toLocaleString() + ' of ' + total.toLocaleString() : '';
  }

  function render() {
    if (!state.ready) return;
    const {from, through} = dateWindow();
    const basis = controls.dateBasis.value;
    state.matches = selectedPermits(from, through, basis);
    state.page = 0;
    element('count').textContent = state.matches.length.toLocaleString() + ' matching permits';
    element('windowStatus').textContent = dateWindowLabel(from, through, basis);
    const empty = element('emptyState');
    empty.hidden = state.matches.length !== 0;
    empty.textContent = empty.hidden ? '' : emptyMessage(from, through);
    element('exportCsv').disabled = !state.matches.length;
    for (const button of sortButtons) {
      const active = button.dataset.sort === state.sort;
      button.querySelector('span').textContent = active ? state.direction === 'asc' ? '▲' : '▼' : '';
      if (active) button.parentElement.setAttribute('aria-sort', state.direction === 'asc' ? 'ascending' : 'descending');
      else button.parentElement.removeAttribute('aria-sort');
    }
    mobileSort.value = state.sort;
    mobileDirection.textContent = state.direction === 'asc' ? 'Ascending' : 'Descending';
    renderPage();
  }

  function setSort(key, toggle = false) {
    if (state.sort === key && toggle) state.direction = state.direction === 'asc' ? 'desc' : 'asc';
    if (state.sort !== key) {
      state.sort = key;
      state.direction = ['score', 'issued', 'units', 'valuation'].includes(key) ? 'desc' : 'asc';
    }
    render();
  }

  function permitDetail(key) {
    const permit = state.byKey.get(key);
    if (!permit) return null;
    const raw = permit.raw || {};
    const contractorRole = config.contractorRole?.(permit) || 'Contractor reported by source';
    const sourceInfo = state.health.get(permit.jurisdiction);
    return {
      title: permit.project_name || permit.address || 'Permit ' + permit.permit_number,
      issuer: permit.jurisdiction,
      id: permit.permit_number,
      classification: [classLabels[permit.classification], permit.permit_type].filter(Boolean).join(' · '),
      milestone: permit.dateBasis === 'observed' ? 'Issuance observed' : 'Issued',
      officialDate: permit.dateBasis === 'official' ? permit.issued_date : null,
      address: permit.address,
      parties: [{name: permit.contractor, role: contractorRole}, {name: permit.owner, role: 'Owner reported by source'}],
      units: permit.units, valuation: permit.valuation, score: permit.score,
      description: config.description?.(permit) ?? (raw.description && raw.description !== permit.project_name ? raw.description : ''),
      evidenceUrl: permit.evidence,
      sourceUrl: permit.evidence ? sourceInfo?.source_url : permit.sourceLink || sourceInfo?.source_url,
      facts: [
        ['First observed issued', permit.dateBasis === 'observed' ? permit.issued_date : null],
        ['Application date', raw.application_date || raw.official_application_date || raw.official_application_timestamp],
        ['Record opened', raw.official_opened_date],
        ['Official permit ID', config.identity?.(permit)],
        ['Source status', permit.status],
        ['Source', permit.source_name],
        ['Source terms', raw.source_notice],
        ['Coverage status', sourceInfo ? healthLabels[sourceInfo.status] || sourceInfo.status : null]
      ]
    };
  }

  function exportCsv() {
    const rows = state.matches.map(permit => {
      const data = {
        ...permit, issued_date: permit.dateBasis === 'official' ? permit.issued_date : '',
        date_basis: permit.dateBasis, observed_issued_date: permit.dateBasis === 'observed' ? permit.issued_date : '',
        evidence_url: permit.evidence, official_permit_id: config.identity?.(permit),
        record_kind: 'building_permit', source_notice: permit.raw?.source_notice
      };
      return csvFields.map(field => data[field]);
    });
    PermitUI.downloadCsv(config.filename, csvFields, rows);
  }

  function renderSourceHealth(sources) {
    const available = new Map();
    for (const permit of state.records) {
      if (!available.has(permit.jurisdiction)) available.set(permit.jurisdiction, new Set());
      const label = classLabels[permit.classification];
      if (label) available.get(permit.jurisdiction).add(label);
    }
    const healthy = sources.filter(source => source.status === 'healthy').length;
    const newest = sources.map(source => source.newest_permit_date).filter(Boolean).sort().at(-1);
    element('coverage').textContent = healthy + ' healthy / ' + sources.length + ' configured issuers';
    element('coverageFreshness').textContent = newest ? 'Newest permit seen: ' + newest : '';
    element('sourceCards').innerHTML = sources.map(source => {
      const esc = escapeHtml;
      const name = esc(source.source);
      const types = [...(available.get(source.source) || [])].sort().join(', ') || 'None published';
      const officialSource = safeUrl(source.source_url);
      const status = healthLabels[source.status] ? source.status : 'error';
      const note = source.note ? '<p>' + esc(source.note) + '</p>' : '';
      const scope = config.issuerScope?.(source.source);
      const retained = source.cached_records == null ? '' : '<p>' + source.cached_records.toLocaleString() +
        ' retained source records · ' + (source.cached_qualifying_records ?? 0).toLocaleString() + ' qualifying</p>';
      return `<article class="health-item">
        <h3>${name} <span class="source-${status}">${esc(healthLabels[source.status] || 'Status unavailable')}</span></h3>
        <p class="muted">Published types: ${esc(types)}</p>
        ${scope ? '<p>' + esc(scope) + '</p>' : ''}
        <p>${(source.records_seen ?? 0).toLocaleString()} source records · ${(source.qualifying_records ?? 0).toLocaleString()} qualifying</p>
        <dl class="health-dates">
          <dt>Latest source date</dt><dd>${esc(source.newest_permit_date || 'Unavailable')}</dd>
          <dt>Last attempt</dt><dd>${esc(dateForDisplay(source.last_attempt_at))}</dd>
          <dt>Last success</dt><dd>${esc(dateForDisplay(source.last_success_at))}</dd>
          <dt>Technical status</dt><dd>${esc(source.technical_status || 'Unavailable')}</dd>
          <dt>Freshness</dt><dd>${esc(source.freshness_status || 'Unavailable')}</dd>
          <dt>Days since newest</dt><dd>${esc(source.days_since_newest_permit ?? 'Unavailable')}</dd>
          <dt>Freshness limit</dt><dd>${esc(source.freshness_threshold_days ?? 'Unavailable')}</dd>
        </dl>
        ${retained}${note}
        ${officialSource ? '<a href="' + esc(officialSource.href) + '" target="_blank" rel="noopener noreferrer">Source information</a>' : ''}
      </article>`;
    }).join('');
  }

  function resetFilters() {
    geography.clear();
    for (const control of Object.values(controls)) control.value = '';
    controls.days.value = '30';
    controls.minScore.value = '30';
    state.sort = 'score';
    state.direction = 'desc';
    render();
  }

  async function readJson(path) {
    const response = await fetch(path, {cache: 'no-cache'});
    if (!response.ok) throw new Error(path + ' returned HTTP ' + response.status);
    return response.json();
  }

  function bindControls() {
    for (const [id, control] of Object.entries(controls)) {
      control.addEventListener(control.type === 'number' || id === 'search' ? 'input' : 'change', render);
    }
    for (const button of sortButtons) button.addEventListener('click', () => setSort(button.dataset.sort, true));
    mobileSort.addEventListener('change', () => setSort(mobileSort.value));
    mobileDirection.addEventListener('click', () => setSort(state.sort, true));
    element('previousPage').addEventListener('click', () => { state.page -= 1; renderPage(); });
    element('nextPage').addEventListener('click', () => { state.page += 1; renderPage(); });
    element('reset').addEventListener('click', resetFilters);
    element('exportCsv').addEventListener('click', exportCsv);
  }

  async function boot() {
    bindControls();
    const [permits, health] = await Promise.allSettled([readJson('data/permits.json'), readJson('data/sources.json')]);
    if (permits.status === 'fulfilled' && Array.isArray(permits.value.permits)) {
      state.records = permits.value.permits.map(preparePermit);
      geography.setRecords(state.records);
      state.byKey = new Map(state.records.map(permit => [permit.key, permit]));
      element('total').textContent = state.records.length.toLocaleString();
      for (const [id, type] of [['single', 'SINGLE_FAMILY'], ['multi', 'MULTIFAMILY'], ['commercial', 'COMMERCIAL']]) {
        element(id).textContent = state.records.filter(permit => permit.classification === type).length.toLocaleString();
      }
      element('valuation').textContent = currency.format(state.records.reduce((sum, permit) => sum + (permit.valuation || 0), 0));
      element('updated').textContent = 'Snapshot ' + (permits.value.generated_at || 'date unavailable');
      state.ready = true;
    } else {
      element('count').textContent = 'Permit data unavailable';
      element('emptyState').textContent = 'The published permit file could not be loaded. Source health and feed links remain available.';
      element('emptyState').hidden = false;
    }
    if (health.status === 'fulfilled' && Array.isArray(health.value.sources)) {
      state.health = new Map(health.value.sources.map(source => [source.source, source]));
      renderSourceHealth(health.value.sources);
    } else {
      element('coverage').textContent = 'Source health unavailable';
    }
    const jurisdictions = [...new Set([
      ...state.records.map(permit => permit.jurisdiction), ...state.health.keys()
    ])].sort((a, b) => collator.compare(a, b));
    for (const jurisdiction of jurisdictions) controls.jurisdiction.add(new Option(jurisdiction, jurisdiction));
    render();
    PermitUI.installDetails(permitDetail);
  }

  boot();
})();
