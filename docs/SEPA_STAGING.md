# Eastern Washington SEPA staging

The standalone collector stages Washington Ecology application notices and environmental milestones. SEPA document and register publication dates have separate fields. Official plat approvals and building permit issue dates need evidence from their respective issuers. The existing Washington permit collector and its Pages workflow use their own history and exports.

## Run the preview

From the repository root in a shell with `PYTHONPATH=src`, run:

```sh
python -m washington_permits.sepa --staging-dir ../wa-sepa-staging
```

Use a dedicated scratch directory and Python with access to the `America/Los_Angeles` IANA timezone. A Python runtime with a bundled IANA database can be used on Windows. The command reports the absolute directory for the staged site and a source health summary. Serve that directory locally and open `/planning.html`:

```sh
python -m http.server --bind 127.0.0.1 --directory "<staged_public_dir>"
```

The staging directory uses `current.json` to select a complete generation under `snapshots/`. Each generation contains `state.json` outside its `public/` directory. Serve only `public/`, which contains the dashboard and matching CSV and JSON. Reuse the staging directory on each refresh to retain observations and revisions. A network, schema, or unreconciled page failure returns a nonzero exit code and stages a failure status with the most recent verified data. A staging write failure leaves the active generation selected. If a process was forcibly stopped and the staging directory is locked, first confirm no refresh is running before removing its empty `.refresh-lock` directory.

## Coverage and identity

- The 120-day pull uses Washington calendar dates and includes a row when either its SEPA document date or register publication date falls inside the window. Older retained rows stay in the preview. Publication freshness and the last successful refresh measure different things.
- Agency and site county must match an explicit configured pair. The register's agency determines the issuer key. A mailing city does not override that key. Missing, compound, and unconfigured counties are outside this pull. A zero quarantine count describes returned rows only.
- One published SEPA number identifies one milestone. Exact, supported agency file numbers link to stable local case IDs. Recognizing a case number is optional, so unlinked notices remain visible. Several milestones may link to the same case, and a document linking multiple cases still counts once. Unfamiliar document codes remain available for review.
- An unchanged replay updates observation time. Revised evidence adds one version linked to the prior evidence. An omitted row carries no closure inference. Case links and related notice IDs preserve separate document identity.

## Release acceptance

Run the offline tests locally with `PYTHONPATH=src` and `python -m unittest discover -s tests -v`. The isolated SEPA acceptance workflow runs from the pull request with read-only repository access. Its live requests use the public source and its snapshots stay in runner scratch storage. It reports evidence for the exact tested commit.

Before an authorized release, run the bounded source replay on the hosted path and record the exact commit and run. Verify a real multipage pull, the eight official control notices, restoration after a simulated failure, and that distinct application and environmental milestones stay linked to the appropriate issuer keys. Check that the dashboard renders the exact export document set and counts, and that health reports a matching last success and latest source dates. Compare the issued permit history, dashboard and CSV permit IDs, and all five RSS GUID sets with the baseline to confirm the planning preview introduced no issued records or identity changes.

| Lead agency | Control notices | Expected evidence |
| --- | --- | --- |
| Richland | `202604689`, `202604980` | Separate notice and determination, each linked to both `PLN-T1-2026-00498` and `PLN-T1-2026-00510` |
| Richland | `202604736`, `202604979` | Separate hearing notice and environmental determination for `PLN-T3A-2026-00008` |
| Pasco | `202604807` | Application notice for `SEPA2026-028`, distinct from Franklin County |
| Walla Walla | `202601229`, `202602937` | Distinct application notices for `PLN4-26-0001` and `PLN4-26-0006` |
| Cheney | `202604813` | Environmental determination for `LUA2026-007` |

`collect_snapshot` in `washington_permits.sepa_source` accepts the exact control numbers as `sepa_numbers`, bounds the pull to the supplied start and end dates, and supports a smaller `page_size` to verify cursor advancement. Use an inclusive start of March 1, 2026 and an exclusive end of December 2, 2026 for this control set. Run a separate normal-scope pull to verify current freshness.

A push or merge to `main` triggers the Washington Pages collection, history write and deployment. Before merging, capture the current dashboard and published exports, the canonical issued history at the matching `main` commit, and existing RSS GUIDs. Review the accepted pull request for changes to collector registrations, classification and ranking, and pin the accepted commit. Require the hosted acceptance workflow and all applicable pull request checks to succeed for that commit.

The release adds the planning page and navigation link, dedicated `sepa-planning.json` and `sepa-planning.csv` exports, and durable SEPA history under `data/` outside Pages. The existing permit collectors continue to produce their issued-only exports and RSS. GitHub Actions retains the `47 */6 * * *` UTC schedule. A verified initial deployment and a verified scheduled collection are separate milestones.

After each release verification run, retain the run link, deployed Pages artifact, and matching history commit. Compare the live planning page and exports to that artifact. Check the existing issued history for retained IDs and new legitimate issued records, then compare RSS GUIDs for entries the rolling feed eligibility and limits retain. Record the result of the first subsequent `schedule` event. Verify collection and persisted milestone identity against its actually served output.

On first-collection failure, the release stops before the production history update and Pages deployment, leaving the previous site available. Once the SEPA history is established, a failed source refresh carries forward the last verified records and timestamps and reports the failed attempt. If generated artifacts or state fail validation, stop the release and inspect the exact commit, previous artifact, and run logs. Preserve retained histories and keep the previous verified publication available during recovery.
