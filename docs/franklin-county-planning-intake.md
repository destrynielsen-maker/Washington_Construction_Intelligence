# Franklin County planning agenda intake

The [County Planning Commission agenda index](https://www.franklincountywa.gov/AgendaCenter/Planning-Commission-2/) provides an HTML agenda and links to the individual case packets. Intake uses saved copies, County case numbers, and official meeting dates. Each listed hearing and reviewed recommendation has its own event key. Events for the same case share a case key. The Washington publisher reads the reviewed file at `data/franklin-county-planning-intake.json` to generate a separate reader, CSV, and JSON. New source editions require manual review.

| Official agenda | Case entries | Example |
| --- | ---: | --- |
| [October 6](https://www.franklincountywa.gov/AgendaCenter/ViewFile/Agenda/_10062026-305?html=true) | 3 | `CUP 2026-07`, proposed Linman detached accessory dwelling, approximately 1,600 square feet |
| [November 3](https://www.franklincountywa.gov/AgendaCenter/ViewFile/Agenda/_11032026-309?html=true) | 3 | `CUP 2026-08`, proposed Corteva hybrid wheat seed facility, approximately 125 by 300 feet |
| [December 1](https://www.franklincountywa.gov/AgendaCenter/ViewFile/Agenda/_12012026-310?html=true) | 1 | `ZC 2026-08`, Harker rezone request |

The [November 3 Planning Commission minutes](https://www.franklincountywa.gov/AgendaCenter/ViewFile/Item/269?fileID=846#page=3) record a positive recommendation for the Corteva facility at Site A, with 24 conditions. The recommendation is a separate observation with the same County case key. Any final County disposition needs independently verified Board evidence. Related SEPA numbers remain cross-references. Pasco municipal planning and structural permits remain in their respective sources. Several agenda items concern rezones, accessory structures, or change of use.

## Local verification

Set `PYTHONPATH=src`, then run:

```sh
python -m unittest discover -s tests -p test_franklin_planning_intake.py -v
python -m washington_permits.franklin_planning_intake --observed-at 2026-12-12T01:03:00Z \
  --agenda 'https://www.franklincountywa.gov/AgendaCenter/ViewFile/Agenda/_10062026-305?html=true' oct.html \
  --agenda 'https://www.franklincountywa.gov/AgendaCenter/ViewFile/Agenda/_11032026-309?html=true' nov.html
```

Local replay across the three reviewed windows produced seven case keys and eight planning observations, including the separately verified recommendation. Replaying the same editions preserved case identity and first observation. A corrected description recorded one earlier version while preserving the other cases.

Use `python -m washington_permits.franklin_planning_publish --repo-root <staging-directory>` after copying the reviewed intake into the staging directory's `data/` folder. Its source health reflects the latest manual review. Scheduled publication republishes that reviewed file.

## Structural permit coverage gap

Use the [County public records request route](https://www.franklincountywa.gov/PublicRecords) for a recurring County-issued structural register. Request October through December 2026 initially, with individually identified permits, explicit original issue dates, jobsite or parcel, issuing authority, municipality or unincorporated area, project or work class, and current stage. Ask for a native CSV or XLSX and recurring delivery. Preserve County-issued Connell scope separately from City of Pasco permits.
