(() => {
  const config = window.PermitDashboardConfig;
  const element = id => document.getElementById(id);
  const sourceGeography = {"Seattle": ["Seattle", "King"], "Richland": ["Richland", "Benton"], "Pasco": ["Pasco", "Franklin"], "Kennewick": ["Kennewick", "Benton"], "City of Yakima": ["Yakima", "Yakima"], "Bellevue": ["Bellevue", "King"], "Vancouver": ["Vancouver", "Clark"], "City of Everett": ["Everett", "Snohomish"], "Tacoma": ["Tacoma", "Pierce"], "Liberty Lake": ["Liberty Lake", "Spokane"], "Rockford": ["Rockford", "Spokane"], "Othello": ["Othello", "Adams"], "Moses Lake": ["Moses Lake", "Grant"], "Spokane County": [null, "Spokane"], "Benton County": [null, "Benton"], "Yakima County": [null, "Yakima"], "Okanogan County": [null, "Okanogan"], "Pierce County": [null, "Pierce"], "Grant County": [null, "Grant"], "Kittitas County": [null, "Kittitas"]};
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
  const view = element('record-view');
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
  const summaryCurrency = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});
  const snapshotTime = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/Denver', year: 'numeric', month: 'short', day: 'numeric',
    hour: 'numeric', minute: '2-digit', timeZoneName: 'short'
  });
  const mountainDate = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/Denver', year: 'numeric', month: '2-digit', day: '2-digit'
  });
  const state = {
    records: [], byKey: new Map(), health: new Map(), matches: [], page: 0, sort: 'issued',
    direction: 'desc', ready: false
  };
  const typeCards = [
    ['single', 'SINGLE_FAMILY'], ['multi', 'MULTIFAMILY'], ['commercial', 'COMMERCIAL']
  ];
  const mainTypes = new Set(typeCards.map(([, type]) => type));
  const classLabels = {
    SINGLE_FAMILY: 'Single family', MULTIFAMILY: 'Multifamily', COMMERCIAL: 'Commercial',
    RESIDENTIAL: 'Residential (type unspecified)', UNKNOWN: 'Type not reported'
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
    const safe = PermitUI.safeExternalUrl(value);
    return safe ? new URL(safe) : null;
  }

  function classificationLabel(value) {
    return classLabels[value] || (value ? String(value).replaceAll('_', ' ') : 'Type not reported');
  }

  function categoryTotals(records) {
    const totals = new Map();
    for (const permit of records) {
      const type = permit.classification || 'UNKNOWN';
      totals.set(type, (totals.get(type) || 0) + 1);
    }
    return [...totals].sort(([a], [b]) => collator.compare(classificationLabel(a), classificationLabel(b)))
      .map(([type, count]) => classificationLabel(type) + ': ' + count.toLocaleString()).join(' · ');
  }

  function isOpportunityView() {
    return view.value === 'opportunities';
  }

  function recordLinks(permit) {
    const evidence = safeUrl(permit.evidence);
    const original = safeUrl(permit.sourceLink);
    const sourceInfo = state.health.get(permit.jurisdiction);
    let source = safeUrl(sourceInfo?.source_url);
    const knownSource = original && (source?.hostname === original.hostname ||
      permit.jurisdiction === 'Laramie County' && original.hostname === 'www.laramiecountywy.gov' &&
      permit.raw?.report_url === permit.source_url);
    let evidenceLabel = 'Open official record';
    let sourceLabel = 'Open source information';
    let linkNote = '';
    if (evidence) {
      if (/\.xlsx?$/i.test(evidence.pathname)) evidenceLabel = 'Open official workbook';
      else if (/^#page=\d+$/.test(evidence.hash)) evidenceLabel = 'Open official report, page ' + evidence.hash.slice(6);
      else if (evidence.hostname === 'socobd.com') evidenceLabel = 'Open official daily report';
    } else if (permit.jurisdiction === 'Kennewick' && original?.hostname === 'www.go2kennewick.com' &&
        original.pathname.toLowerCase().startsWith('/archivecenter/viewfile/')) {
      source = original;
      sourceLabel = 'Open latest report';
      linkNote = 'This report URL changes weekly and may no longer contain this permit. The collected fields preserve the original report period, page and document hash.';
    } else if (['Deschutes County', 'Redmond'].includes(permit.jurisdiction) && original?.hostname === 'webapps.deschutes.org' && original.pathname === '/CDDPermits/') {
      source = original;
      sourceLabel = 'Open issued report results';
      linkNote = 'These are report results, not a permanent permit page. Find permit ' + permit.permit_number + ' in the report; results can move between pages.';
    } else if (knownSource && /\.pdf$/i.test(original.pathname)) {
      source = original;
      sourceLabel = 'Open official report PDF';
      linkNote = 'The source provides a report without a verified page link for this permit. Find permit ' + permit.permit_number + ' in the document.';
    } else if (knownSource && (/(?:FeatureServer|MapServer)\/\d+\/?$/i.test(original.pathname) ||
        original.hostname === 'www.arcgis.com' && original.pathname === '/home/item.html')) {
      source = original;
      sourceLabel = 'Open source dataset';
      linkNote = 'A verified permit-specific link is not published. Search this official dataset for permit ' + permit.permit_number + '.';
    } else if (knownSource && /\/(?:search\/permit\.aspx|lookup-record)\/?$/i.test(original.pathname) &&
        !original.searchParams.has('ActivityNo')) {
      source = original;
      sourceLabel = 'Search official source';
      linkNote = 'A verified permit-specific link is not published. Search the source for permit ' + permit.permit_number + '.';
    } else if (!evidence) {
      // An unrecognized record URL may identify a different permit. Only use the
      // issuer's source page as navigation; retain the original URL as collected text.
      linkNote = 'A verified official record link is not published. The original source URL is included in the collected fields.';
    }
    return {
      evidenceUrl: evidence?.href || '', evidenceLabel,
      sourceUrl: source?.href || '', sourceLabel, linkNote
    };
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
      permit.permit_type, permit.classification, classificationLabel(permit.classification),
      permit.jurisdiction, permit.building_use, config.identity?.(permit)
    ].join(' ').toLowerCase();
    return {
      ...permit, collectedRecord: permit, key: permitKey(permit), dateBasis, searchText,
      sourceLink: sourceUrl?.href || '', evidence: sourceUrl ? config.evidence(sourceUrl, permit) : ''
    };
  }

  function numberOrNull(value) {
    if (typeof value !== 'number' && (typeof value !== 'string' || !value.trim())) return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  function dateForDisplay(value) {
    if (!value) return 'Unavailable';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? 'Unavailable' : date.toLocaleString();
  }

  function dateWindow() {
    // Either explicit endpoint defines a custom range and replaces the rolling preset.
    if (controls.issuedFrom.value || controls.issuedTo.value) {
      return {from: controls.issuedFrom.value, through: controls.issuedTo.value, custom: true};
    }
    const rollingDays = Number(controls.days.value);
    if (!rollingDays) return {from: '', through: '', custom: false};

    // Count today as day one. Use UTC only for calendar arithmetic across DST changes.
    const {year, month, day} = Object.fromEntries(
      mountainDate.formatToParts(new Date()).map(({type, value}) => [type, value])
    );
    const start = new Date(Date.UTC(Number(year), Number(month) - 1, Number(day) - rollingDays + 1));
    return {
      from: start.toISOString().slice(0, 10), through: [year, month, day].join('-'), custom: false
    };
  }

  function dateWindowLabel(from, through, basis, custom) {
    const minScore = isOpportunityView() ? Number(controls.minScore.value) : 0;
    const maxScore = isOpportunityView() ? numberOrNull(controls.maxScore.value) : null;
    if (!from && !through && !basis && !minScore && maxScore == null) return '';
    const period = from && through ? from + ' through ' + through : from ? 'Since ' + from
      : through ? 'Through ' + through : 'All dates';
    const evidence = basis === 'official' ? 'official issue dates'
      : basis === 'observed' ? 'first observed issued dates' : 'all date evidence';
    const range = custom ? 'Custom dates · ' + period : through ? period + ' (Mountain calendar)' : period;
    const parts = [range, evidence];
    if (minScore) parts.push('Score ' + minScore + '+');
    if (maxScore != null) parts.push('Maximum score ' + maxScore);
    return parts.join(' · ');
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
    const minScore = isOpportunityView() ? Number(controls.minScore.value) : 0;
    const maxScore = isOpportunityView() ? numberOrNull(controls.maxScore.value) : null;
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
        (!classification || (permit.classification || 'UNKNOWN') === classification) &&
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
    const links = recordLinks(permit);
    const number = links.evidenceUrl ? '<a data-action="official-record" href="' + esc(links.evidenceUrl) +
      '" target="_blank" rel="noopener noreferrer" aria-label="' + esc(permit.permit_number + ' — ' + links.evidenceLabel) +
      '">' + esc(permit.permit_number) + '</a>' : '<span>' + esc(permit.permit_number) + '</span>';
    const officialUrl = links.evidenceUrl || links.sourceUrl;
    const official = officialUrl ? '<br><a data-action="official-source" href="' + esc(officialUrl) +
      '" target="_blank" rel="noopener noreferrer">' + esc(links.evidenceUrl ? links.evidenceLabel : links.sourceLabel) + '</a>'
      : '<br><span class="muted">Official link unavailable</span>';
    const details = '<br><a data-action="view-details" href="' + href + '">View details</a>';
    const owner = config.showOwner ? '<td data-label="Owner"><span>' + esc(permit.owner || '—') + '</span></td>' : '';
    const confidence = config.showConfidence && permit.new_construction_confidence
      ? '<br><span class="muted">' + esc(permit.new_construction_confidence) + '</span>' : '';
    const valuation = numberOrNull(permit.valuation);
    const score = isOpportunityView() ? '<td data-label="Score"><strong>' + esc(permit.score ?? '—') +
      '</strong></td>' : '';
    return `<tr data-permit-key="${esc(permit.key)}">
      <td data-label="Project"><span><a href="${href}"><strong>${esc(project)}</strong></a>${otherAddress
        ? '<br><span class="muted">' + esc(otherAddress) + '</span>' : ''}</span></td>
      <td data-label="Jurisdiction"><span>${esc(permit.jurisdiction)}</span></td>
      <td data-label="Record" class="record-actions"><div>${number}${details}${official}${confidence}</div></td>
      <td data-label="Milestone"><span>${dateType}${date}</span></td>
      ${owner}
      <td data-label="Contractor"><span>${esc(permit.contractor || '—')}</span></td>
      <td data-label="Type"><span><span class="badge">${esc(classificationLabel(permit.classification))}</span>
        <br><span class="muted">${esc(permit.permit_type)}</span></span></td>
      <td data-label="Units"><span>${esc(permit.units ?? '—')}</span></td>
      <td data-label="Valuation"><span>${valuation == null ? '—' : currency.format(valuation)}</span></td>
      ${score}
    </tr>`;
  }

  function renderPage() {
    const total = state.matches.length;
    const start = state.page * pageSize;
    const end = Math.min(start + pageSize, total);
    element('rows').innerHTML = state.matches.slice(start, end).map(permitRow).join('');
    element('shownStatus').textContent = total ? 'Showing ' + (start + 1).toLocaleString() + '–' +
      end.toLocaleString() + ' of ' + total.toLocaleString() + ' matching permits · ' + pageSize + ' per page'
      : 'Showing 0 permits';
    resultTable.hidden = !total;
    pager.hidden = total <= pageSize;
    element('previousPage').disabled = state.page === 0;
    element('nextPage').disabled = end >= total;
    element('pageStatus').textContent = total
      ? (start + 1).toLocaleString() + '–' + end.toLocaleString() + ' of ' + total.toLocaleString() : '';
  }

  function renderMatchingSummary(records) {
    const totals = new Map();
    let valuation = 0;
    let reported = 0;
    for (const permit of records) {
      totals.set(permit.classification, (totals.get(permit.classification) || 0) + 1);
      const amount = numberOrNull(permit.valuation);
      if (amount != null) {
        valuation += amount;
        reported += 1;
      }
    }
    const other = records.filter(permit => !mainTypes.has(permit.classification));
    element('matchingTotal').textContent = records.length.toLocaleString();
    for (const [id, type] of typeCards) {
      element(id).textContent = (totals.get(type) || 0).toLocaleString();
    }
    element('additionalTypesCard').hidden = !other.length;
    element('additionalTypes').textContent = other.length.toLocaleString();
    element('additionalTypesBreakdown').textContent = categoryTotals(other);
    element('valuation').textContent = reported ? summaryCurrency.format(valuation) : '—';
    element('valuationCoverage').textContent = 'Value reported for ' + reported.toLocaleString() +
      ' of ' + records.length.toLocaleString() + ' records';
  }

  function render() {
    if (!state.ready) return;
    const {from, through, custom} = dateWindow();
    const basis = controls.dateBasis.value;
    state.matches = selectedPermits(from, through, basis);
    state.page = 0;
    element('count').textContent = state.matches.length.toLocaleString() + ' matching permits of ' +
      state.records.length.toLocaleString() + ' published';
    renderMatchingSummary(state.matches);
    const opportunities = isOpportunityView();
    element('permits-heading').textContent = opportunities ? 'Sales opportunities' : 'Building permits';
    element('score-min').hidden = !opportunities;
    element('score-max').hidden = !opportunities;
    element('score-sort-option').hidden = !opportunities;
    element('score-sort-option').disabled = !opportunities;
    element('windowStatus').textContent = dateWindowLabel(from, through, basis, custom);
    const empty = element('emptyState');
    empty.hidden = state.matches.length !== 0;
    empty.textContent = empty.hidden ? '' : emptyMessage(from, through);
    element('exportCsv').disabled = !state.matches.length;
    for (const button of sortButtons) {
      if (button.dataset.sort === 'score') button.parentElement.hidden = !opportunities;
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
    const links = recordLinks(permit);
    return {
      title: permit.project_name || permit.address || 'Permit ' + permit.permit_number,
      issuer: permit.jurisdiction,
      id: permit.permit_number,
      classification: [classificationLabel(permit.classification), permit.permit_type].filter(Boolean).join(' · '),
      milestone: permit.dateBasis === 'observed' ? 'Issuance observed' : 'Issued',
      officialDate: permit.dateBasis === 'official' ? permit.issued_date : null,
      address: permit.address,
      parties: [{name: permit.contractor, role: contractorRole}, {name: permit.owner, role: 'Owner reported by source'}],
      units: permit.units, valuation: permit.valuation, score: permit.score,
      description: config.description?.(permit) ?? (raw.description && raw.description !== permit.project_name ? raw.description : ''),
      ...links,
      collectedRecord: permit.collectedRecord,
      facts: [
        ['First observed issued', permit.dateBasis === 'observed' ? permit.issued_date : null],
        ['Application date', raw.application_date || raw.official_application_date || raw.official_application_timestamp],
        ['Record opened', raw.official_opened_date],
        ['Official permit ID', config.identity?.(permit)],
        ['Source status', permit.status],
        ['Source', permit.source_name],
        ['Coverage note', sourceInfo?.note],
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
      const label = classificationLabel(permit.classification);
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
        <p>${source.technical_status === 'error' ? 'Latest collection unavailable' :
          'Latest collection: ' + (source.records_seen ?? 0).toLocaleString() + ' source records · ' +
          (source.qualifying_records ?? 0).toLocaleString() + ' qualifying'}</p>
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

  function applyViewDefaults() {
    geography.clear();
    for (const control of Object.values(controls)) control.value = '';
    controls.days.value = '0';
    controls.minScore.value = '0';
    state.sort = isOpportunityView() ? 'score' : 'issued';
    state.direction = 'desc';
    render();
  }

  function resetFilters() {
    view.value = 'building';
    applyViewDefaults();
  }

  async function readJson(path) {
    const response = await fetch(path, {cache: 'no-cache'});
    if (!response.ok) throw new Error(path + ' returned HTTP ' + response.status);
    return response.json();
  }

  function revealLinkedDisclosure() {
    const id = window.location.hash.slice(1);
    if (['coverage-panel', 'downloads', 'rss'].includes(id)) element(id).open = true;
  }

  function bindControls() {
    view.addEventListener('change', applyViewDefaults);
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
    window.addEventListener('hashchange', revealLinkedDisclosure);
    revealLinkedDisclosure();
  }

  async function boot() {
    bindControls();
    const [permits, health] = await Promise.allSettled([readJson('data/permits.json'), readJson('data/sources.json')]);
    if (permits.status === 'fulfilled' && Array.isArray(permits.value.permits)) {
      state.records = permits.value.permits.map(preparePermit);
      geography.setRecords(state.records);
      state.byKey = new Map(state.records.map(permit => [permit.key, permit]));
      element('total').textContent = state.records.length.toLocaleString();
      const extraTypes = [...new Set(state.records.map(permit => permit.classification || 'UNKNOWN'))]
        .filter(type => !mainTypes.has(type));
      for (const type of extraTypes) controls.classification.add(new Option(classificationLabel(type), type));
      const generatedAt = permits.value.generated_at;
      const timestamp = generatedAt ? new Date(generatedAt) : null;
      if (timestamp && !Number.isNaN(timestamp.getTime())) {
        element('updated').textContent = snapshotTime.format(timestamp);
        element('updated').setAttribute('datetime', generatedAt);
      } else {
        element('updated').textContent = 'Time unavailable';
      }
      state.ready = true;
    } else {
      element('count').textContent = 'Permit data unavailable';
      element('updated').textContent = 'Time unavailable';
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
