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
    if (permit.jurisdiction === 'Bellevue') return permit.raw?.source_description;
  },
  contractorRole(permit) {
    return permit.raw?.source_role || 'Contractor reported by source';
  }
});
