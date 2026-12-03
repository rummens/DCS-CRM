# Task: Stage 3 – ingest customers from Google Forms and the Ops portal

## Context
Read README.md and `chart/twenty-crm/files/gitlab_crm_sync.py` first. Stage 2 is done: a CronJob that ticks every
minute, honours "sync now" requests, and writes run records (status, logs) into Twenty (`gitlabSyncRuns`).
Stage 3 adds two inbound pipelines. Same rules as stage 2: Python standard library only (no pip, the image is a
plain UBI python image in an air-gapped cluster), umbrella chart only, vendored chart untouched.

## Hard constraint: nothing calls into the cluster
Twenty is never reachable from the internet, so no webhooks and no push from Google. Every pipeline **pulls**.
Each pipeline is split into two steps with a file contract between them:
  `fetch` (source-specific) -> normalized JSON (schemas below) -> `import` (Twenty upsert, source-agnostic)
In-cluster both steps run in one job. If production forbids outbound traffic to Google, `fetch` can run on
the connected side and only the JSON file crosses over (`import --from-file x.json`). Build that split now.

## Step 0 – Refactor (small)
- Move the shared code (env, log, call with retries, Twenty client, run records, tick/sync-now logic) into
  `files/crmlib.py`. `gitlab_crm_sync.py` imports it; behaviour must not change (run it once, zero diffs).
- Generalise run records: one Twenty object `syncRun` with a `job` select (GITLAB, GOOGLE_FORMS, OPS_PORTAL)
  instead of one object per job. Migrate `gitlabSyncRuns` (test data, so dropping old runs is fine – ask me first).
- Untrack `files/__pycache__` and add `__pycache__/` to `.gitignore` and a `.helmignore`.

## Pipeline A – Google Forms sign-ups
Source: the form's linked **Google Sheet**, read with the Sheets API v4 and a **service account** (sheet
shared read-only with the service account's email). Read the current Google docs for the token flow (JWT bearer
grant, RS256). Python's standard library cannot sign RS256, so sign the JWT by calling the `openssl` CLI
(`openssl dgst -sha256 -sign key.pem`) via subprocess. Check whether the stage 2 image ships `openssl`; if not,
switch this job to the non-minimal `ubi9/python-312` image (check it there too) – don't add pip packages. Don't use the Forms API unless you can show a reason.
- Normalized schema `signup.v1`: `{sourceId, submittedAt, email, firstName, lastName, department, needs, raw{...}}`.
  `sourceId` = sha256(timestamp + email). Column mapping comes from values (`googleForms.columns`), not code.
- Twenty: new custom object `signup` with: title, submittedAt, department, needs (rich text), raw answers,
  `sourceId` (unique), `status` select NEW/ACCEPTED/REJECTED/DUPLICATE (default NEW), relation to Person,
  optional relation to Company.
- Import: skip if `sourceId` exists. Find the Person by email or create them. **Never create a Company from a
  sign-up** – a human triages: picks or creates the Company, sets status, and flips `syncToGitlab`.
- Secret `google-forms-sync` holds the service-account JSON. Egress needed: `oauth2.googleapis.com`,
  `sheets.googleapis.com` – support `HTTPS_PROXY` and list both hosts in README for the firewall request.
- Test: I'll create a test form + sheet and share it with the service account; ask me for the sheet ID and key.
  Submit 3 responses (one with an email that already exists in Twenty). Second run imports nothing.

## Pipeline B – Ops portal (dummy, parked)
The real API isn't available. Build the adapter seam and a fixture, not a mock server.
- `fetch_ops_portal()` with two modes: `fixture` (reads JSON from a mounted ConfigMap, the default) and `http`
  (raises NotImplementedError with a clear message, plus a TODO listing what we need: base URL, auth, paging, fields).
- Normalized schema `tenant.v1`: `{opsPortalId, name, department, focalPoints[{email, firstName, lastName}],
  namespaces[{name, cluster, cpuRequestCores, memoryRequestGi, storageGi, pods}], collectedAt}`.
  Fixture: 4 tenants – 2 matching existing customers by name, 1 new, 1 with zero namespaces.
- Twenty: Company gets `opsPortalId` (unique key) and read-only-by-convention rollups `namespaceCount`,
  `cpuRequestCores`, `memoryRequestGi`, `storageGi`, `usageUpdatedAt`. New custom object `namespace`
  (name, cluster, the same metrics, `active` boolean, lastSeen) related to Company.
- Matching: `opsPortalId`; else exact (case-insensitive) Company name, then store the id; else create the Company
  with `syncToGitlab=false`. Focal points: upsert Person by email, link to Company, never overwrite edited names.
- Field ownership: the importer writes ONLY the fields listed above. Namespaces missing from a run are set
  `active=false`, never deleted. Store only the latest snapshot – history stays in Prometheus/chargeback.

## Deployment
- One CronJob per pipeline (`googleFormsSync.*`, `opsPortalSync.*` in values; disabled by default, enabled in
  values-crc.yaml), same tick/sync-now/run-record pattern, same restricted-v2 and resource sizing as stage 2.
- Each script supports `--dry-run`, `--fetch-only --out x.json` and `--from-file x.json`.

## Done when
- Both pipelines run via CronJob on CRC, a second run makes zero changes, run records show in Twenty.
- A sign-up can be triaged by hand into an ACCEPTED status with a Company, and the GitLab sync picks that company up
  once `syncToGitlab` is set.
- README has a stage 3 section: data flow, schemas, field ownership, egress hosts, and the open list for the real
  Ops portal API.
