window.PermitDashboardConfig = Object.freeze({
  filename: 'washington-construction-matching.csv',
  showConfidence: false,
  evidence(url, permit) {
    const hostname = url.hostname;
    const route = url.pathname.toLowerCase();
    const page = String(permit.raw?.source_page || '');
    if (hostname === 'services.seattle.gov' && route.endsWith('/linktorecord.aspx') && url.searchParams.has('altId')) {
      return url.href;
    }
    if (hostname === 'selfservice.ci.richland.wa.us' && url.hash.startsWith('#/permit/')) return url.href;
    if (hostname === 'services.arcgis.com' && route.includes('/permits_issued_to_date') &&
        route.endsWith('/query') && url.searchParams.has('where')) return url.href;
    const workbookRow = permit.raw?.source_row;
    if (permit.jurisdiction === 'Vancouver' && url.protocol === 'https:' && !url.port &&
        hostname === 'www.cityofvancouver.us' &&
        /^\/wp-content\/uploads\/\d{4}\/\d{2}\/\d{4}-\d{2}-\d{2}\.xlsx$/.test(route) &&
        !url.hash && !url.search && permit.raw?.source_sheet === 'Building Permits Processed for' &&
        Number.isInteger(workbookRow) && workbookRow > 1) return url.href;
    if (permit.jurisdiction === 'Bellevue' && url.protocol === 'https:' && !url.port &&
        hostname === 'permitsearch.mybuildingpermit.com' && !url.hash && !url.search &&
        /^\d{2} \d{6} BS$/.test(permit.permit_number) && permit.raw?.source_permit_type === 'BS' &&
        url.pathname === '/PermitDetails/' + encodeURIComponent(permit.permit_number) + '/Bellevue') return url.href;
    if (permit.jurisdiction === 'Tacoma' && url.protocol === 'https:' && !url.port && !url.hash &&
        hostname === 'services3.arcgis.com' && /^BLD[RC]N\d{2}-\d{4}$/.test(permit.permit_number) &&
        route === '/scwjh1pd8wsn5t5y/arcgis/rest/services/accela_permit_data_(tacoma)_dev/featureserver/0/query' &&
        permit.raw?.source_item_id === 'b2ce2f149c1447bdafc2b5f750cba1a7' && url.searchParams.get('f') === 'html' &&
        url.searchParams.get('where') === "permit_number = '" + permit.permit_number + "'") return url.href;
    if (permit.jurisdiction === 'Pierce County' && url.protocol === 'https:' && !url.port && !url.hash &&
        !url.username && !url.password && hostname === 'open.piercecountywa.gov' &&
        route === '/resource/nhnt-v7ka.json' && permit.raw?.source_item_id === 'nhnt-v7ka' &&
        /^[1-9][0-9]*$/.test(permit.permit_number) && url.searchParams.size === 2 &&
        url.searchParams.get('applicationnumber') === permit.permit_number &&
        url.searchParams.get('$select') === 'applicationnumber,issueddate,siteaddress,applicationstatus,applicationtype,worktype,buildingtype,housingtype,dwellingunits,workdescription') return url.href;
    if (permit.jurisdiction === 'City of Everett' && url.protocol === 'https:' && !url.port && !url.hash &&
        !url.username && !url.password && hostname === 'data.everettwa.gov' &&
        route === '/resource/3w3u-656c.json' && permit.raw?.source_item_id === '3w3u-656c' &&
        /^R?B\d{4}-\d{3,5}$/.test(permit.permit_number) && url.searchParams.size === 2 &&
        url.searchParams.get('permitno') === permit.permit_number &&
        url.searchParams.get('$select') === 'permitno,issueddate,applieddate,approveddate,siteaddress,permittype,permitsubtype') return url.href;
    if (permit.jurisdiction === 'City of Yakima' && url.protocol === 'https:' && !url.port && !url.hash &&
        !url.username && !url.password && hostname === 'gis.yakimawa.gov' && /^B\d{6}$/.test(permit.permit_number) &&
        route === '/arcgis/rest/services/planning/buildingpermits/featureserver/0/query' &&
        permit.raw?.source_item_id === '6104409637724e28955cf08114ba4bc3' &&
        url.searchParams.get('f') === 'pjson' && url.searchParams.get('returnGeometry') === 'false' &&
        url.searchParams.getAll('where').length === 1 &&
        url.searchParams.get('where') === "PermitID = '" + permit.permit_number + "'") return url.href;
    const spokaneReport = /^\/documents\/business\/statistics\/daily-activity-report\/(20\d{2})\/daily-activity-report-\1-\d{2}-\d{2}\.pdf$/;
    const spokanePage = permit.raw?.source_page;
    if (permit.jurisdiction === 'City of Spokane' && permit.source_name === 'City of Spokane Daily Activity Report' &&
        /^B\d{7}BLD[CR]$/.test(permit.permit_number) && url.protocol === 'https:' && !url.port &&
        !url.username && !url.password && !url.search && hostname === 'static.spokanecity.org' &&
        spokaneReport.test(url.pathname) && Number.isInteger(spokanePage) && spokanePage >= 1 && spokanePage <= 100 &&
        url.hash === '#page=' + spokanePage) return url.href;
    const officialReport = (
      (hostname === 'www.go2kennewick.com' && route.startsWith('/archivecenter/viewfile/')) ||
      (['www.yakimacounty.us', 'www.grantcountywa.gov', 'www.okanogancounty.gov'].includes(hostname) &&
        route.startsWith('/documentcenter/view/')) ||
      (hostname === 'moseslakewa.gov' && route === '/archive.aspx' && url.searchParams.has('ADID')) ||
      (['www.bentoncountywa.gov', 'www.co.kittitas.wa.us', 'www.othellowa.gov'].includes(hostname) &&
        /^#page=\d+$/.test(url.hash))
    );
    if (officialReport && /^#page=\d+$/.test(url.hash)) return url.href;
    if (officialReport && /^\d+$/.test(page)) {
      url.hash = 'page=' + page;
      return url.href;
    }
    return '';
  },
  description(permit) {
    if (['Bellevue', 'Tacoma', 'City of Yakima'].includes(permit.jurisdiction)) return permit.raw?.source_description;
  },
  contractorRole(permit) {
    return permit.raw?.source_role || 'Contractor reported by source';
  }
});
