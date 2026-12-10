# Washington Rep Permit / Prospecting Source Directory

Use **planning/development sources for early leads** and **issued building permits to confirm construction is moving**.

| Market | Rep source | Best use |
|---|---|---|
| Seattle | https://data.seattle.gov/Permitting/Building-Permits/76t5-zqzr | City open-data permit research |
| Seattle | https://www.seattle.gov/construction-and-inspections/resources/research-a-project | Permit/site-history research, project team and documents |
| Seattle | https://web.seattle.gov/sdci/ShapingSeattle/buildings | Map-based property/building permit prospecting |
| Seattle | https://services.seattle.gov/Portal/Customization/SEATTLE/welcome.aspx | Individual permit / project lookup |
| Bellevue | https://bellevuewa.gov/development-activity | Active development, major projects, permit map and weekly bulletin |
| Bellevue | https://bellevuewa.gov/city-government/departments/development/permits | Permit search / MyBuildingPermit |
| Tacoma | https://aca-prod.accela.com/tacoma/Default.aspx | Search permit records and project status |
| Spokane | https://aca.spokanepermits.org/ | Building and planning record search |
| Clark County | https://permits.clark.wa.gov/pub/lms/Default.aspx?PosseMenuName=PC_Search | Search permits by address, number, contractor, date or project |
| Clark County | https://www2.clark.wa.gov/forms/permits/buildinghist.asp | Permit type codes and permit-history search |
| Vancouver, WA | https://cityofvancouver.myrelayview.com/Permits | City permit lookup / inspections / status |
| King County | https://aca-prod.accela.com/kingco | Unincorporated King County permit and application search |
| Pierce County | https://www.piercecountywa.gov/permit | County permit dashboard / applications |
| Pierce County | https://open.piercecountywa.gov/Maps-and-Geospatial/Permits-Pierce-County/nhnt-v7ka | Official geocoded issue dates for explicit new detached homes. Tacoma and other cities are separate. |
| Snohomish County | https://www.snohomishcountywa.gov/2299/Project-Status | Current and historical permit/project search |
| Everett | https://onlinepermits.everettwa.gov/etrakit/default.aspx | Permit and project search |
| Everett | https://data.everettwa.gov/Responsive-and-Responsible-Government/Trakit-Permits/3w3u-656c | Official City-issued building permit dates, separate from Snohomish County |
| Bellingham | https://permits.cob.org/etrakit/ | Permit/project/property search |
| Olympia | https://ci-olympia-wa.smartgovcommunity.com/Public/Home | Public permit / parcel portal |
| Lacey | https://trakitweb.ci.lacey.wa.us/eTRAKiT/ | Permit portal / project lookup |

## Priority next automated collectors

1. Bellevue permit/open-data feeds
2. Clark County LMS
3. Tacoma Accela
4. Spokane Accela
5. Snohomish County permit search
6. Everett / Bellingham eTRAKiT
7. Olympia / Lacey
8. Tri-Cities (Richland, Kennewick, Pasco)

### Pierce County coverage

The collector covers the two most recent completed Sunday–Saturday weeks of the official Pierce County Planning and Public Works geocoded permit extract. It checks the exact original issue date and selects explicit new primary detached homes with usable sites. The source omits permits without mapped locations. Commercial, multifamily, trade and accessory work are outside this initial scope. Published permit facts link to the official record. Pierce County provides its GIS data as is and without warranty. [Full Pierce County GIS Data Terms of Use](https://matterhorn.piercecountywa.gov/disclaimer/PierceCountyGISDataTermsofUse.pdf)

### City of Everett coverage

The public TRAKiT extract provides original issued dates separately from the application and approval dates. The collector reconciles the two most recent completed Sunday–Saturday weeks and publishes explicit new primary detached, commercial, or townhouse buildings with verified Everett jobsites. Current status and inspections are unavailable in this extract. The application and exports carry the City's required attribution and disclaimer with each Everett permit. [City of Everett Open Data Terms of Use](https://www.everettwa.gov/2464/Open-Data-Terms-of-Use-and-Privacy)
