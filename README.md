# Twenty CRM on OpenShift (CRC test instance)

Twenty **v2.65.0** (tag `twenty/v2.65.0`, commit `3e8fd89`), umbrella Helm chart around the unmodified upstream chart.
URL: https://twenty.apps-crc.testing (edge TLS Route).

## Layout
```
chart/twenty-crm/
  Chart.yaml, values.yaml (prod-like), values-crc.yaml (CRC overrides), UPSTREAM.md
  charts/twenty/      vendored upstream chart (unmodified; tests/ omitted)
  templates/          Secret, CNPG Cluster, Redis, Route, CronJobs (Argo sync waves -3,-2,-1,+1,+2)
  files/              job scripts (ConfigMap `crm-scripts`): crmlib.py (shared), gitlab_crm_sync.py,
                      google_forms_sync.py, ops_portal_sync.py, ops-portal-fixture.json
scripts/vendor.sh     replace charts/twenty from a new upstream tag
scripts/twenty_schema.py   idempotent: create the custom objects/fields/relations in Twenty (run once per workspace)
scripts/twenty_views.py    idempotent: views, kanban and the "Customer status" dashboard in Twenty (run after twenty_schema.py)
tests/                offline checks (python3 tests/test_google_forms.py)
```

## Architecture (namespace `twenty-crm`)
| Pod | Source | Storage |
|---|---|---|
| `twenty-server` (runs migrations + cron registration in entrypoint) | upstream chart | PVC `twenty-server` (5Gi, `.local-storage`), PVC `twenty-docker-data` (100Mi) |
| `twenty-worker` (`yarn worker:prod`, migrations/cron disabled) | upstream chart | none |
| `twenty-db-1` (CNPG, 1 instance, PG17, service `twenty-db-rw`) | umbrella | PVC `twenty-db-1` (5Gi) |
| `twenty-redis` (redis 7.4, noeviction, no persistence, probes) | umbrella | none |

Secrets: `twenty-tokens` (keys `accessToken` = APP_SECRET, `encryptionKey`) created from `values.yaml` placeholders
(**dev-only, in git by decision**; replace with a SealedSecret of the same name/keys and set `secrets.create=false`).
`twenty-db-app` (key `password`) is created by CNPG.

## Values reference (main knobs)
| Key | Meaning |
|---|---|
| `twenty.image.{repository,tag}` | image + pinned tag (mirror here). Upstream `appVersion` lags, always set tag |
| `route.host`, `twenty.server.env.SERVER_URL` | must match (`https://<host>`) |
| `postgres.cnpg.{enabled,instances,image,storage,resources}` | CNPG Cluster; if disabled, point `twenty.db.external.*` elsewhere |
| `redis.{image,resources}` | umbrella Redis |
| `secrets.*` | placeholder secrets |
| `twenty.securityContext.{runAsUser,fsGroup}: null` | removes upstream hardcoded UID 1000 so `restricted-v2` works |
| `twenty.server.extraEnv` / `twenty.worker.extraEnv` | telemetry off, ENCRYPTION_KEY, worker DISABLE_* flags |

## Deploy from scratch
```
oc whoami --show-server    # must be https://api.crc.testing:6443
helm upgrade --install twenty chart/twenty-crm -n twenty-crm --create-namespace -f chart/twenty-crm/values-crc.yaml
oc wait --for=condition=Available deploy/twenty-server -n twenty-crm --timeout=400s
```
Then open the URL, sign up, create workspace, create an API key (Settings -> APIs & Webhooks).
Prereq: CloudNativePG operator installed (it is on this CRC).

## Tear down
```
helm uninstall twenty -n twenty-crm
oc delete pvc --all -n twenty-crm            # server/docker-data PVCs (helm keeps them? delete anyway)
oc delete cluster.postgresql.cnpg.io --all -n twenty-crm   # if anything remains
oc delete project twenty-crm
oc get pv | grep twenty-crm                  # StorageClass is Retain: delete Released PVs manually
```

## SCC findings
All four pods run under **restricted-v2** (UID assigned from namespace range, e.g. 1001460000, gid 0). 0 restarts.
**anyuid not needed.** Only change: upstream hardcodes `runAsUser/fsGroup: 1000`, nulled via values.
Nothing for the security team to justify.

## Outbound traffic
Disabled: `TELEMETRY_ENABLED=false`, `ANALYTICS_ENABLED=false` (default), Sentry/exception driver unset, billing off, no OAuth/email providers configured.
Not disabled / not verified:
- `ENTERPRISE_API_URL` defaults to `https://twenty.com/api/enterprise` (enterprise key validation; used only if an enterprise key is set; unverified under no-egress).
- Init containers pull `postgres:16-alpine` (hardcoded upstream, no mirror value) from Docker Hub -> needs mirror/pull-through in air-gap.
- Front-end/third-party calls (fonts, icons, link previews) not audited in the browser. Test with an egress NetworkPolicy before prod.

## Upgrades / migrations
Server entrypoint: if schema `core` is missing -> `database:init:prod`; always runs `command:prod upgrade` and `cache:flush`.
Worker has `DISABLE_DB_MIGRATIONS=true`. Upgrade = `scripts/vendor.sh <tag>`, update UPSTREAM.md, bump `twenty.image.tag`.
Server uses `Recreate` strategy (RWO PVCs) -> short downtime. Upgrade runs sequential steps (707 on first install; slow, ~1 min).

## Stage 2 hint
Company fields: `gitlabLabel`, `syncToGitlab`, `gitlabIssues`. Labels are `customer/<slug>`.

## Smoke test result
- Pods healthy, migrations done (85 `core` tables). Early "relation does not exist" errors in server log are `cache:flush`/upgrade probing before init, harmless.
- REST on Company: create, list, update, delete OK (Bearer API key).
- `gitlabLabel` created via `POST /rest/metadata/fields`.
- Seeded: Flight Ops, Ground Systems, MRO Analytics, each with label, 1 Person (companyId), 1 Note (noteTarget).
- Workspace creation/sign-up was a manual browser step (introspection disabled; sign-up API flow not stable).

## Argo CD
`argocd/application.yaml` (Application `twenty-crm` in `openshift-gitops`, path `chart/twenty-crm`, `values-crc.yaml`, automated sync).
Private repo needs a credential first: see `argocd/repo-secret.example.yaml`. The Helm-installed release can be adopted (same resource names); no uninstall needed.
Namespace `twenty-crm` must be allowed for the Argo controller (OpenShift GitOps: label `argocd.argoproj.io/managed-by=openshift-gitops`).

## Stage 2: GitLab sync (Twenty -> GitLab, one-way)
Twenty is the source of customers; GitLab the source of issues. No issue data is stored in Twenty.
Test target: GitLab.com **free tier** (no epics, no custom fields) -> **issues**, group labels, and a managed block in the issue description.

**Design**
- Labels `customer/<slug>` (single slash; scoped `::` labels are mutually exclusive). Stable key = Twenty `gitlabLabel`; set once from the slugified name if empty, never changed.
- Company field `syncToGitlab` (boolean, default false) opts a company in; `gitlabIssues` (Links) is set by the job to the group issue list filtered by the label.
- Group label per customer: color fixed, description `<name> - <Twenty URL>`. Labels are never deleted.
- **No pinned comments in GitLab** (only open feature requests). Instead the job maintains a block at the very top of each labelled issue's description between `<!-- crm:start -->` / `<!-- crm:end -->`: table with customer, link to Twenty and label chip. Text outside the block is never touched. Removing all customer labels removes the block; renaming a company updates the label description (and the name in blocks on next change).
- GitLab custom fields (`CRM` text field) are Premium/Ultimate only and were dropped. On Ultimate the block approach still works; epics need the group epics API (not implemented).

**Run**: `chart/twenty-crm/files/gitlab_crm_sync.py` (stdlib only, `--dry-run` prints the plan, non-zero exit on errors, 429 backoff, idempotent: second run = 0 changes).
Shared code (env, HTTP with retries, Twenty client, run records, tick/sync-now) is in `files/crmlib.py`. Env: `GITLAB_URL`, `GITLAB_GROUP`, `GITLAB_TOKEN`, `TWENTY_URL` (internal), `TWENTY_PUBLIC_URL`, `TWENTY_API_KEY`, `LABEL_PREFIX`, `LABEL_COLOR`, `GITLAB_CA_BUNDLE`, `TWENTY_CA_BUNDLE`.
(Script lives in the chart because `.Files.Get` cannot read outside it.)

**Status, logs and \"Sync now\" inside Twenty** (no OpenShift UI needed): custom object **Sync run** (sidebar; field *Job* = GITLAB / GOOGLE_FORMS / OPS_PORTAL, shared by all three jobs).
Every run writes a record: status (Requested/Running/Success/Failed), trigger (Manual/Schedule), start/finish, duration, customers, issues seen, changes, errors, full log, **Raw log** (every HTTP call with status/ms, retries/429s, full tracebacks, pod name; no tokens), history: last 200.
**To sync now: open Sync runs -> + New -> pick the Job -> Save** (a new record defaults to status Requested, Job GITLAB); within ~1 minute it turns Running -> Success/Failed with the log. Several requests at once are served by one run.
The object and fields come from `scripts/twenty_schema.py` (metadata API, not Helm; see Stage 3).
Not a Twenty *app* (front components / logic functions): that needs the Node build/publish toolchain and, for a real button, a service with Kubernetes RBAC. A command-menu button via a Twenty app is a possible later upgrade.

Crashes before the script can reach Twenty (bad env/config, Twenty down) cannot create a record: see the failed Job/pod logs in OpenShift (`oc logs job/<name> -n twenty-crm`).

**Deploy**: `gitlabSync.enabled=true` (values-crc.yaml): CronJob ticks every minute (`--tick`; real sync every `intervalMinutes`=10 or on request; `concurrencyPolicy: Forbid`), sync-wave 2, restricted SCC, scripts from ConfigMap `crm-scripts`.
Create the secret once (never in values): `oc create secret generic gitlab-sync -n twenty-crm --from-literal=GITLAB_TOKEN=... --from-literal=TWENTY_API_KEY=...`.
Image `registry.access.redhat.com/ubi9/python-312-minimal` must be mirrored for air-gap. Internal GitLab CA: ConfigMap with key `ca-bundle.crt`, set `gitlabSync.caConfigMap`.

**Token**: GitLab group/personal access token with scope `api` and at least Developer role on the group (labels: group Developer+, issue edit: project Reporter+). Twenty: API key.

**Failure modes**
- Typing a *new* label name into an issue creates a **project** label that shadows/blocks the group label. Pick from the dropdown. Fix: delete the project label, rerun.
- Two companies with the same `gitlabLabel`: second is skipped, error logged, exit 1.
- Humans editing the block: overwritten on the next run (10 min); GitLab keeps description history. A damaged block (deleted start/end marker, duplicated, moved) is repaired, text outside the block is kept. Lost cause: someone also deletes the customer labels (then the block is intentionally removed).
- Any HTTP/API error -> logged, exit non-zero, CronJob marked failed (retry next run; `backoffLimit: 0`).
- Issues in archived/ moved projects or without edit permission fail the PUT and are reported.

## Stage 3: ingest (Google Forms sign-ups, Ops portal tenants)

Nothing calls into the cluster: every pipeline **pulls**, in two steps with a JSON file contract between them.
```
Google Sheet (form responses) --fetch--> signup.v1 JSON --import--> Twenty: Signup (+ Person)
Ops portal (fixture | http)   --fetch--> tenant.v3 JSON --import--> Twenty: Tenant, Namespace, Tenant access (+ Person), Company rollups
```
In-cluster both steps run in one CronJob. If production forbids outbound traffic to Google, run `fetch` on the connected side and carry the file over:
`python3 google_forms_sync.py --fetch-only --out x.json` ... `python3 google_forms_sync.py --from-file x.json` (`--fetch-only` needs no Twenty access). Every script also has `--dry-run` and `--tick` (cron: run records + sync now).

**One-time schema**: `TWENTY_URL=... TWENTY_API_KEY=... python3 scripts/twenty_schema.py` creates objects `syncRun`, `signup`, `tenant`, `namespace`, `tenantAccess`, the Company fields (`sigla`, `costCenters`, rollups), `Person.opsPortalUser` and the relations. Safe to re-run. (`job` is a reserved field name in Twenty, so the select is `jobType`.)

### Twenty UI: sync runs, customer status, dashboard
`python3 scripts/twenty_views.py` (after `twenty_schema.py`; same env) builds the UI on top of the schema. Safe to re-run; existing views/widgets are matched by name and left alone.
- **Sync runs** stay one menu item. Field **Source** (`jobType`, coloured: 🦊 GitLab, 📋 Google Forms, 🛠 Ops portal) and **Result** (`result`: ⏳ Pending, ✅ Passed, ❌ Failed, written by every job run) are columns of *All Sync runs*; the view tabs/dropdown give one view per source plus **❌ Failed** (across all sources).
- **Company** gets **Customer status** (`customerStatus`: 🆕 New (default), 🎯 Potential, ✅ Onboarded, 👋 Offboarded) and **Origin** (`origin`: 👤 Manual, 📋 Google Forms, 🛠 Ops portal, 🦊 GitLab; default Manual). *Who* created a manually created company is Twenty's built-in **Created by** field (person or API key), shown next to Origin in the views. No job creates companies today, so Origin is Manual for all; a future job that creates companies must set `origin` itself. Existing companies were backfilled: Onboarded when `syncToGitlab` was on, otherwise New, Origin Manual.
- Views: **Customer pipeline** (kanban by status, first Company view, cards show origin/created by/sigla/cost centers/namespaces/CPU, column counts): drag a card to change the customer's status; **Customers by status** (table).
- Dashboard **Customer status**: tiles per status, pie by status, bar by origin, namespaces per customer, sync runs by result. Built through Twenty's internal metadata GraphQL API (no public contract): if a Twenty upgrade breaks the script, the views/dashboard can still be edited by hand in the UI.
- Status is a free label today; nothing in the jobs depends on it (e.g. the GitLab sync still keys on `syncToGitlab`). Natural next step: sync only Onboarded customers, and move Onboarded -> Offboarded automatically when all tenants are inactive.

### Pipeline A: Google Forms
- Source: the form's linked **Sheet**, Sheets API v4, **service account** (share the sheet read-only with its e-mail). Token = JWT bearer grant, RS256 signed with the `openssl` CLI (stdlib cannot). The `ubi9/python-312-minimal` image has **no openssl** -> this job uses `ubi9/python-312` (has it; checked). Forms API not used: the sheet has everything.
- Secret `google-forms-sync` (key `sa.json` = service-account JSON). Values: `googleFormsSync.sheetId`, `.range` (tab), `.columns` (normalized field -> sheet header), optional `.proxy` (`HTTPS_PROXY`).
- Egress for the firewall request: **`oauth2.googleapis.com`** and **`sheets.googleapis.com`** (HTTPS 443).
- `signup.v1`: `{sourceId, submittedAt, email, firstName, lastName, department, needs, raw{}}`, `sourceId = sha256(timestamp + email)` (raw serial value of the timestamp cell, so it is stable). Timestamps are converted from the sheet's time zone to UTC.
- Twenty `signup`: title, submittedAt, department, needs (rich text), rawAnswers, `sourceId` (unique), status NEW/ACCEPTED/REJECTED/DUPLICATE (default NEW), relation Person, relation Company (empty).
- Import: skip when `sourceId` exists; Person found by e-mail (primary or additional, case-insensitive) or created. **A sign-up never creates a Company.** Triage by hand: open the Sign-up, set status, pick/create the Company, then set `syncToGitlab` on that Company: the GitLab job picks it up on its next run.

### Pipeline B: Ops portal (tenants, namespaces, users)
Spec: `docs/ops-control-plane-api.yaml`. Endpoints used: `/tenants/`, `/namespaces/` (paged, `page_size=500`), `/finops/quotas/` (per-namespace requests + limits), `/devex/project-rosters/` (owners + users), `/devex/devspaces/`, `/platform/gpu-allocations/`, `/finops/unattributed-spend/`, `/capsules/`. Namespace names are unique, so these join by name. Egress, security posture, Helm/mirror data, flows etc. are deliberately not imported (decision: only quota/ownership/GPU/spend + capsule counts).

**Data model** (Tenant is *not* the customer: a customer may own several tenants, a tenant belongs to at most one customer):
```
Company (customer, human-curated) 1 --- n Tenant 1 --- n Namespace
                                          Tenant 1 --- n Tenant access n --- 1 Person   (role OWNER|USER)
```
- `tenant`: name, cluster, siglum, costCenter, requester, requestTicket, active, **environment** (PROD/DEV/UNKNOWN), namespaceCount, capsuleCount (active capsules), cpu/memory/storage requests, cpu/memory limits, gpuCount (sums over active namespaces), usageUpdatedAt, relation Company.
- `namespace`: name, cluster, lifecycle, **environment** (PROD/DEV/UNKNOWN), siglum, isDevspace, isCso, active, cpu/memory/storage requests, cpu/memory limits, gpuCount, gpuAllocationType, unattributedReason (spend not attributed to a cost center, with the portal's reason), relation Tenant, relation **Devspace owner** (Person, from `/devex/devspaces/`).
- **Environment rule**: derived from the portal's free-text `lifecycle`: values in `opsPortalSync.prodLifecycles` (default `prod,production,prd`) = PROD, any other non-empty value = DEV, empty = UNKNOWN. A tenant is PROD if any of its active namespaces or capsules is PROD, else DEV if it has any, else UNKNOWN. **Check the real lifecycle values** and adjust `prodLifecycles`.
- `tenantAccess`: Person x Tenant junction (accessRole OWNER wins over USER, namespaceCount, active). Tenant level, not namespace level, on purpose: it keeps the record count manageable (users x tenants instead of users x namespaces) and is what a customer view needs ("who works on this customer's tenants"). Namespace-level membership stays in the portal.
- Person gets `opsPortalUser` (filter the flood of platform users out of sales views). People are matched by e-mail (case-insensitive), created if unknown (name guessed from `first.last@`), existing names never overwritten.
- Company gets `sigla`, `costCenters` (comma separated, maintained by hand) and the rollups `namespaceCount`, `cpuRequestCores`, `memoryRequestGi`, `storageGi`, `usageUpdatedAt` (sum over its active linked tenants).

**Linking tenants to customers** (the hard part with many existing tenants): the importer never creates a Company and never overwrites a link set by a human. It links an *unlinked* tenant automatically only when its siglum or cost center matches **exactly one** Company's `sigla`/`costCenters` (ambiguous matches are logged as WARN). Everything else stays unlinked: in Twenty make a Tenants table view filtered `Company is empty`, grouped by siglum/cost center, and bulk-set the Company (or fill the Company's `sigla`/`costCenters` once and the next run links all tenants for you). A CSV import of tenant -> company also works. People follow via their tenant access, no extra link needed.

- `tenant.v3` contract: `{schema, collectedAt, tenants[{name, cluster, siglum, costCenter, requester, requestTicket, active, environment, capsuleCount, namespaces[{name, cluster, lifecycle, environment, siglum, isDevspace, isCso, active, cpuRequestCores, memoryRequestGi, storageGi, cpuLimitCores, memoryLimitGi, gpuCount, gpuAllocationType, unattributedReason, devspaceOwner, owners[], users[]}]}]}`.
- `fetch_ops_portal()` modes: `fixture` (default; `files/ops-portal-fixture.json` in the portal's API shapes, goes through the same `normalize()` as real responses) and `http` (`opsPortalSync.url`, secret `ops-portal-sync`: `TOKEN`, optional `SESSION`, optional CA ConfigMap).
- **Field ownership**: the importer writes only the objects/fields above; plus `Tenant.company` when empty. Gone from portal -> `active=false` (namespaces, access), never deleted. An empty tenant list aborts the run (outage guard). Latest snapshot only, history stays in Prometheus/chargeback. `usageUpdatedAt` is only touched when the numbers change, so re-runs make 0 changes.
- **Open questions for the portal team**:
  1. **Auth**: `/tenants/` and `/namespaces/` are `cookieAuth` (session) in the spec, only the finops/devex endpoints accept `Authorization: Token`. We need a token for all four endpoints; until then `SESSION` can hold a session cookie (expires, fragile). **Status: being asked.**
  2. ~~Is `siglum` / `cost_center` a reliable pointer to the customer?~~ **Yes (confirmed)**: auto-linking by `sigla`/`costCenters` is the primary path.
  3. Quotas are reservations in Git ("requests"), not measured usage: fine for sizing, say so on the customer page. Live usage would come from Prometheus.
  4. ~~Service accounts in the rosters?~~ **No (confirmed)**, every roster entry is a person. Still open: expected volume (tenants, namespaces, users) to size the first load (about 1 REST write per record).
  5. Tenant name unique across clusters? (we key tenants and namespaces by name).
  6. `/capsules/` is `cookieAuth` only in the spec (like tenants/namespaces): needs token auth too. Capsules are only counted per tenant, their quota is not imported.
  7. Which `lifecycle` values exist, and which mean PROD (drives the Environment attribute)?

**Deploy**: `googleFormsSync.*` / `opsPortalSync.*` in values (disabled by default; ops enabled in `values-crc.yaml`), one CronJob each (`google-forms-sync`, `ops-portal-sync`), restricted-v2, same sizing as stage 2. All use the Twenty API key from secret `twentyApiSecret` (default `gitlab-sync`).

## Backup (Kasten K10, draft)
`templates/kasten-policy.yaml` (values `kasten.*`, off by default) renders one K10 Policy for the whole namespace (CNPG PVC + file storage). Unverified draft; the remaining work, decisions and real values are in `docs/integration-checklist.md`.

## Open TODOs
- [ ] Backup: see `docs/integration-checklist.md` section 1 (K10 policy is a draft, restore never tested).
- [ ] Stage 3: answers to the portal questions above (auth first), then `opsPortalSync.mode=http`; Google Forms live test with the real sheet; schema script does not yet cover the stage 2 Company fields (`gitlabLabel`, `syncToGitlab`, `gitlabIssues`); run `twenty_schema.py` from an Argo PostSync hook instead of by hand.
- [ ] Stage 3 prod: mirror `ubi9/python-312`; firewall request for the two Google hosts (or the `--fetch-only` split).
- [ ] Replace placeholder secrets in `values.yaml` with SealedSecrets (`twenty-tokens`: `accessToken`, `encryptionKey`), set `secrets.create=false`.
- [ ] Argo CD: add custom Lua health check for CNPG `Cluster` so sync wave -2 waits for ready.
- [ ] Upstream Deployments cannot carry sync-wave annotations without a patch (wave 0 only).
- [ ] Decide on the small `.patch` (applied by `scripts/vendor.sh`): configurable init image (hardcoded `postgres:16-alpine`), worker init containers/probes for Redis/server readiness.
- [ ] Mirror images for air-gap: `twentycrm/twenty`, `redis`, `postgres:16-alpine` (init), CNPG `postgresql` image.
- [ ] Verify in the final cluster that an `ImageTagMirrorSet` covers `docker.io/library/postgres` (hardcoded `postgres:16-alpine` init container in server+worker; present even with external DB). Already set up there per team; just confirm.
- [ ] Outbound audit: egress-blocked test (NetworkPolicy), check `ENTERPRISE_API_URL` (twenty.com) and browser/front-end third-party calls.
- [ ] Worker may restart on cold start (no Redis/server wait); watch in Argo.
- [ ] CRC cleanup: 11 projects stuck Terminating (kyverno, harbor, ...), 74 Released PVs, dead pods (not approved yet).
- [ ] Stage 2 prod: self-managed GitLab Ultimate, internal CA, mirror UBI python image, replace PAT with a group/service-account token, consider epics API.
- [ ] Revoke the smoke-test API key (no expiry) once done.
- [ ] Argo onboarding: private repo needs a repo credential (see Argo section).

## Summary
Twenty v2.65.0 runs on CRC with CNPG Postgres, Redis, server and worker, all under restricted-v2 (no anyuid), exposed via an edge-TLS Route; migrations ran automatically, REST CRUD works, `gitlabLabel` exists, and three seeded customers with person and note are in place. Only the first signup needed a browser. Before Argo CD: replace placeholder secrets with SealedSecrets, mirror images (including the hardcoded `postgres:16-alpine` init image), add a Lua health check for CNPG, decide whether the small worker-ordering patch is worth it, and run an egress-blocked test to prove the outbound list.
