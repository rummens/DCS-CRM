# Integration checklist (CRC test -> final environment)

For the agent/person who moves this repo into the real GitOps environment and validates it. Everything here was built
and tested on **CRC (OpenShift Local)** with placeholder values and fixtures. Tick items off in this file as they are done.
Background and design: `README.md`. Portal API: `docs/ops-control-plane-api.yaml`.

Legend: **[value]** a real value is needed, **[decide]** a human decision, **[draft]** written but never run against the real thing,
**[verify]** an assumption that was not or could not be tested (also collected in Part 3).

What is in the repo:
| Part | What | Tested on CRC |
|------|------|---------------|
| `chart/twenty-crm` | umbrella chart around the **unmodified** vendored upstream Twenty chart (v2.65.0), CNPG Postgres, Redis, Route | yes |
| `files/gitlab_crm_sync.py` | Twenty companies -> GitLab group labels + managed block in issues (stage 2) | yes, against gitlab.com (free tier) |
| `files/google_forms_sync.py` | Google Sheet (form) -> Twenty sign-ups (stage 3A) | **parsing + JWT signing offline only, never against Google** |
| `files/ops_portal_sync.py` | Ops portal -> tenants, namespaces, access, rollups (stage 3B) | **fixture only, never against the real portal** |
| `files/crmlib.py` | shared code, run records ("Sync runs" in the UI) | yes |
| `scripts/twenty_schema.py`, `twenty_views.py` | custom objects/fields/relations, views, kanban, dashboard in Twenty | yes (CRC); dashboard rendering not eyeballed |
| `templates/kasten-policy.yaml` | K10 backup policy | **[draft] never applied** |

---

# Part 1 - Integrate the repo (do in this order)

## 1.1 Repo and Argo CD
- [ ] **[decide]** Where the chart lives in the real codebase (own repo vs a path in the platform monorepo). Keep `chart/twenty-crm/charts/twenty/` (vendored upstream) **unmodified**; upgrades go through `scripts/vendor.sh <tag>` and `UPSTREAM.md`.
- [ ] Delete/replace the CRC-only files: `chart/twenty-crm/values-crc.yaml` (create `values-<env>.yaml` instead), `argocd/application.yaml` (target repo URL, `targetRevision`, project, destination, value file), `argocd/repo-secret.example.yaml`.
- [ ] **[value]** Argo `AppProject`: allow the destination namespace, plus the Kasten policy namespace if K10 is used, and the kinds used here (`postgresql.cnpg.io/Cluster`, `route.openshift.io/Route`, `batch/CronJob`, `config.kio.kasten.io/Policy`).
- [ ] Argo health check for `postgresql.cnpg.io/Cluster` (custom Lua in `argocd-cm`, `resource.customizations.health.postgresql.cnpg.io_Cluster`) so sync wave -2 really waits for a healthy DB. Not done yet.
- [ ] Sync options for the Application: `CreateNamespace=true` (if the platform allows it; otherwise create the namespace with its labels/quotas first), `SkipDryRunOnMissingResource=true` if CRDs (CNPG, K10) are installed by another Application in the same sync.
- [ ] **[verify]** Sync waves behave as intended on the real Argo (-3 secret, -2 CNPG, -1 Redis, 0 upstream Deployments, +1 Route, +2 ConfigMap `crm-scripts` + CronJobs, +3 K10 policy). Upstream Deployments cannot carry wave annotations without a patch (wave 0 only): the worker may restart a few times on a cold start until DB/Redis/server are up.
- [ ] **[decide]** Patch the vendored chart after all? A small `.patch` applied by `vendor.sh` could (a) make the hardcoded `postgres:16-alpine` init image configurable, (b) add worker init containers/probes. Currently decided: no patch (use an ITMS/IDMS for the image).

## 1.2 Cluster prerequisites
- [ ] CloudNativePG operator installed (tested: **v1.30.0**). Check that the `Cluster` spec in `templates/cnpg-cluster.yaml` is valid for the operator version in the target cluster.
- [ ] StorageClass for the DB (`postgres.cnpg.storage.storageClass`, **[value]** `size` - values.yaml says 5Gi, size it for real) and for the two Twenty PVCs (upstream chart values `twenty.persistence...`).
- [ ] **[decide]** `postgres.cnpg.instances` (CRC runs 1; production should be >= 2 with anti-affinity) and resources.
- [ ] **[decide]** Redis is a single Deployment without persistence or HA (queues/cache are lost on restart). Acceptable? If not: persistence, or an existing platform Redis (`redis.enabled=false` + upstream env).
- [ ] Pod Security / SCC: all pods ran under **restricted-v2** on CRC with `runAsUser`/`fsGroup` nulled in values (upstream hardcodes 1000). **[verify]** against the real cluster's admission policies (Kyverno/Gatekeeper rules were not part of CRC).
- [ ] NetworkPolicies (if default-deny): allow ingress-controller -> `twenty-server:3000`; `twenty-server`,`twenty-worker` -> `twenty-db-rw:5432` and `twenty-redis:6379`; CronJob pods -> `twenty-server:3000` and their external targets (see 1.5).
- [ ] ResourceQuota / LimitRange of the namespace fits: CronJobs run every minute (small pods: 20m/64Mi requests).
- [ ] Route: **[value]** host, TLS (edge in the chart; adapt to the platform's certificate/ingress practice).
- [ ] Time zone: CronJob schedules and K10 run in the cluster time zone.

## 1.3 Images (air-gap): mirror and pin
- [ ] Mirror and set in values (prefer digests): `twentycrm/twenty:v2.65.0`, `docker.io/library/redis:7.4-alpine`, `ghcr.io/cloudnative-pg/postgresql:17`, `registry.access.redhat.com/ubi9/python-312-minimal` (GitLab + Ops portal jobs), `registry.access.redhat.com/ubi9/python-312` (Google Forms job: needs the `openssl` CLI; the minimal image has none).
- [ ] **[verify]** An `ImageTagMirrorSet`/`ImageDigestMirrorSet` covers `docker.io/library/postgres` for the **hardcoded** init image `postgres:16-alpine` (present in server + worker even with an external DB; the team said ITMS exists, confirm for this exact repo).
- [ ] **[verify]** `openssl` exists in the mirrored `ubi9/python-312` image and the job pod can run it as the random restricted UID.
- [ ] Image pull secrets, if the mirror needs them.

## 1.4 Secrets (SealedSecrets; never in values)
- [ ] `twenty-tokens` (`accessToken`, `encryptionKey`) -> SealedSecret with the **same name and keys**, then `secrets.create=false`. The placeholder values in `values.yaml` are dev-only and must not reach production. The `encryptionKey` must be kept forever (restore needs it).
- [ ] `gitlab-sync`: `GITLAB_TOKEN` (**[value]** group/service-account token with scope `api`, Developer on the group; not a personal PAT), `TWENTY_API_KEY`. The Twenty API key is shared by all three jobs via `twentyApiSecret` (default secret name `gitlab-sync`): **[decide]** rename to something neutral, or one key per job.
- [ ] `google-forms-sync`: key `sa.json` = service-account JSON; the sheet is shared read-only with the service account's e-mail.
- [ ] `ops-portal-sync`: `TOKEN` (and optional `SESSION` cookie as a fallback) - see Part 3, item 1.
- [ ] Kasten location-profile credentials (Appendix A).
- [ ] **Revoke** the smoke-test credentials created on CRC: the Twenty API key (no expiry) and the GitLab PAT used for testing; both also sit in the CRC secret `gitlab-sync`.

## 1.5 Values for the environment (`values-<env>.yaml`)
- [ ] `route.host`, `twenty.server.env.SERVER_URL` (public URL; also used for links written into GitLab).
- [ ] `gitlabSync.enabled`, `.gitlabUrl` (self-managed GitLab), `.group` (top-level group path), `.caConfigMap` (ConfigMap with key `ca-bundle.crt` for an internal CA), `.labelPrefix`, `.intervalMinutes`.
- [ ] `googleFormsSync.enabled`, `.sheetId`, `.range` (tab name), `.columns` (map normalized field -> **exact** sheet header), `.proxy`, `.secretName`.
- [ ] `opsPortalSync.enabled`, `.mode=http`, `.url`, `.secretName`, `.caConfigMap`, `.prodLifecycles` (portal `lifecycle` values meaning PROD), `.intervalMinutes`.
- [ ] Schedules: each job ticks every minute (`schedule`), runs for real every `intervalMinutes` or on a "sync now" request.
- [ ] Egress (firewall/proxy requests): Google: `oauth2.googleapis.com`, `sheets.googleapis.com` (443); GitLab URL; Ops portal URL; plus image registries. Twenty itself: see the outbound audit in Part 3.

## 1.6 First deployment and one-time Twenty setup
- [ ] Sync the Application. Expected: CNPG cluster healthy, Redis, `twenty-server` (runs migrations on first start), `twenty-worker`, Route. Keep the jobs disabled (`*.enabled=false`) until step 6.
- [ ] Open the URL and create the first user/workspace in the browser (needed once; no API for it). **[decide]** how users log in later (SSO/OIDC? invitations need SMTP?) and how to disable open sign-up. Not configured on CRC.
- [ ] In Twenty create a **named** API key for the jobs (Settings > APIs; give it an expiry and note the rotation date). **[verify]** which role/permissions the key has and whether a least-privilege role is possible without an enterprise key.
- [ ] Create the secrets from 1.4.
- [ ] Run the schema: `TWENTY_URL=... TWENTY_API_KEY=... python3 scripts/twenty_schema.py` then `python3 scripts/twenty_views.py` (workstation with access to the Route, or an ephemeral pod with the repo; stdlib only, Python 3.12). Idempotent, safe to re-run. **Not yet in Helm / Argo**: **[decide]** run it manually after each Twenty upgrade or build an Argo PostSync hook Job.
- [ ] Create the stage-2 Company fields by hand (not covered by the schema script yet): `gitlabLabel` (text), `syncToGitlab` (boolean), `gitlabIssues` (links). The GitLab job needs them.
- [ ] Fill `sigla` / `costCenters` on the Companies (comma separated) so tenants auto-link on the next Ops-portal run. Set `customerStatus` for existing companies (default New).
- [ ] Enable the jobs one by one (`gitlabSync`, `opsPortalSync`, `googleFormsSync`) and validate each (Part 2).
- [ ] Enable Kasten last (Appendix A).

## 1.7 Upgrades (Twenty)
- [ ] `scripts/vendor.sh <tag>`, bump `twenty.image.tag`, sync, then re-run both schema scripts and the Part 2 smoke test. The scripts use Twenty's metadata REST API and (for the dashboard only) its **internal** metadata GraphQL API, which has no stability contract: expect to fix `twenty_views.py` after upgrades (the views/dashboard can also be edited by hand).

---

# Part 2 - Validate (expected result in the right column)

| # | Check | Expected |
|---|-------|----------|
| 1 | `oc get pods -n <ns>` | `twenty-db-*`, `twenty-redis`, `twenty-server`, `twenty-worker` Running, restarts 0-2 on first start; `oc get pod -o yaml | grep scc` = restricted-v2 (no anyuid) |
| 2 | Open the URL, log in, create a company via UI and via REST (`POST /rest/companies`) | works; the record shows "Created by" |
| 3 | `twenty_schema.py` twice | second run prints `schema up to date` only |
| 4 | `twenty_views.py` twice | second run prints nothing new; open Sync runs, Company (Customer pipeline), Tenants, Dashboards > Customer status |
| 5 | Sync runs > New (Source GITLAB) > Save | within ~1 min Status Success, Result Passed, log filled; also check Raw log |
| 6 | GitLab: set `syncToGitlab` on a test company | group label `customer/<slug>` created, issues carrying it get the managed "Customers" block; remove label -> block removed; edit the block by hand -> repaired next run |
| 7 | Run each job twice | second run: 0 changes |
| 8 | Ops portal job in `http` mode, then compare counts with the portal (`/tenants`, `/namespaces`, `/users`) | tenants, namespaces, access rows match; PROD/DEV plausible; limits/GPU/capsule counts spot-checked on 3 tenants; people created are flagged "Ops portal user" |
| 9 | Auto-link | tenants whose siglum/cost center equals a Company's `sigla`/`costCenters` are linked; ambiguous ones logged as WARN and left empty; a link set by hand is never overwritten |
| 10 | Remove a namespace/user in the portal (test tenant) | next run: namespace/access `active=false`, nothing deleted |
| 11 | Submit 3 Google Form responses (one with an existing e-mail) | 3 sign-ups, status New; the existing person is reused; no Company created; second run imports 0 |
| 12 | Triage: set a sign-up ACCEPTED, link/create a Company, set `syncToGitlab` | GitLab sync picks the company up on its next run |
| 13 | Break each job on purpose (wrong token) | run record shows Failed + log; K10/alerts see the failed Job |
| 14 | Stop Twenty briefly | the next job pods fail with `Connection refused` (no run record possible: this is only visible as a failed Job) -> make sure there is an alert on failed Jobs |
| 15 | Egress-blocked test (NetworkPolicy deny-all egress + allowed list) | Twenty works; note every blocked destination (see Part 3, item 20) |
| 16 | K10: first scheduled backup, then a restore into a scratch namespace | see Appendix A |
| 17 | Argo: delete a CronJob/ConfigMap by hand | self-heal restores it; no OutOfSync loop on `crm-scripts` |

Alerts to add: failed Jobs in the namespace (`kube_job_status_failed`), CNPG cluster not ready, K10 policy failures, API-key expiry date.

---

# Part 3 - Things to verify (not known or not tested today)

Ordered roughly by risk. Write the answer next to each item.

## Ops portal (never run against the real API; spec only)
1. **Authentication.** In the spec only `devex/*`, `finops/*`, `network/*`, `platform/*`, `security/*`, `stack/*` accept `Authorization: Token`; **`/tenants/`, `/namespaces/` and `/capsules/` are session-cookie only**. The client sends `Authorization: Token <TOKEN>` on every call and an optional `Cookie: sessionid=<SESSION>`. Needed: token auth for those three endpoints (being asked of the portal team). A session cookie expires and is a fragile fallback.
2. **Lifecycle values** and which mean PROD (drives Environment on Tenant/Namespace/capsules). Default `prod,production,prd`; everything else non-empty = DEV. Also check whether `cluster` or the siglum would be a better environment signal.
3. **Keys.** Tenants and namespaces are keyed by **name** only. Verify names are unique across clusters (a tenant on two clusters would collide).
4. **Units.** The spec names the fields `mem_requests_gb`, `mem_limits_gb`, `storage_requests_gb`; Twenty fields are labelled **Gi**. Check whether the portal means GB or GiB and relabel or convert.
5. **Quota semantics.** Values are reservations in Git ("requests"/limits), not measured usage. Check that `/finops/quotas/` covers all namespaces (including devspaces, CSO) and what happens for decommissioned ones.
6. **Siglum / cost center -> customer.** Confirmed "reliable" by the team; verify the format (case, whitespace, one siglum used by several customers?) because auto-link requires an **exact, unambiguous** match and only sets an empty link.
7. **Paging.** `page_size=500` assumed accepted by `/tenants/` and `/namespaces/`; check the max page size and that `next` is null on the last page.
8. **Volume and runtime.** Number of tenants, namespaces, users. First load = about one Twenty REST write per record. Check the first run fits `activeDeadlineSeconds: 600` of the CronJob (otherwise raise it or batch), whether Twenty rate-limits the API key, and that a re-run after a partial run converges.
9. **People.** Rosters contain only people (no service accounts, confirmed). Check e-mail case/aliases: persons are matched by primary and additional e-mail, case-insensitive; someone present in Twenty under a different address will be duplicated. Names are guessed from `first.last@`, never overwrite existing names.
10. **Devspace owner** from `/devex/devspaces/`: confirm `devspace_user` is an e-mail that exists in the rosters.
11. **Capsules** are only counted per tenant (active ones); their quota is not imported. Confirm that is enough.
12. **Empty/partial responses.** The importer aborts when the portal returns 0 tenants (outage guard). Check how the real portal behaves during maintenance (empty 200 vs 5xx).

## Google Forms (never run against Google)
13. **JWT bearer flow with `openssl dgst -sha256 -sign`** inside the pod: signing is unit-tested offline against a local key only. Test the real service account, the scope `spreadsheets.readonly`, and the token endpoint through the proxy (`HTTPS_PROXY`, `NO_PROXY` for the Twenty service).
14. **Timestamps.** The Sheets API returns serial dates in the sheet's time zone; converted to UTC. Verify against real rows. `sourceId` uses the raw serial value, so it stays stable, but a later change of the sheet's time zone would shift the displayed submission time.
15. **Header mapping.** `googleForms.columns` must match the real headers exactly (case-insensitive); the job fails with a clear message if one is missing. A renamed question breaks the import until the values are updated.
16. **Identity of a response** = sha256(timestamp + email). Two responses by the same person in the same second would collapse into one; edited responses or deleted rows are not propagated (insert-only).
17. **Personal data.** Sign-ups store free text and raw answers: check retention, deletion and the GDPR basis; the Sheet itself is the source of truth and also holds the data.

## GitLab (tested on gitlab.com free only)
18. **Self-managed Ultimate** differs from the free tier used in testing: epics, service accounts, different rate limits. The design deliberately uses group labels + a managed block in the issue description (no epics). Check: group label API on the real instance, token type, that issue `search` in description works without Elasticsearch at the real issue count, internal CA (`gitlabSync.caConfigMap`), archived projects (PUT fails and is reported), description size limits with many customers per issue.
19. **Label shadowing**: typing a *new* label name into an issue creates a project label that blocks the group label; known behaviour, documented; check the team's habits.

## Twenty
20. **Outbound traffic audit.** Telemetry/analytics are disabled by env, but not proven under an egress block: `ENTERPRISE_API_URL` defaults to twenty.com, the browser may call third-party hosts (fonts, icons, link previews). Run the egress-blocked test (Part 2, #15) and record every destination.
21. **Permissions.** Importer-owned objects (Tenant, Namespace, Tenant access, Sync runs) can be edited by any workspace user; a user could fake a "sync now" or change imported fields (the next run overwrites most of them). **[verify]** whether Twenty roles can make these read-only and whether that needs an enterprise licence (air-gap).
22. **Metadata APIs.** `twenty_schema.py` and `twenty_views.py` rely on `/rest/metadata/*` (objects, fields, views, viewFields, viewFilters, viewGroups) and, for the dashboard, `POST /metadata` GraphQL (internal, unstable). Verified on v2.65.0 only. Field names `job` and `role` are reserved in Twenty (we use `jobType`, `accessRole`). `isUnique` on custom fields worked on v2.65.0.
23. **Dashboard** and kanban were created through the API but not looked at in a browser: check the four status tiles (their filter), the pies/bars, the kanban column counts and card fields.
24. **Rich text / relation writes** (sign-up `needs` as `{"markdown": ...}`, relations by `...Id`) worked on v2.65.0; re-check after upgrades.
25. **API key** expiry, rotation and the user shown as "Created by" for records the jobs create (the key's name).
26. **Login/SSO, SMTP, open sign-up** not configured (see 1.6).

## Database and backup
27. CNPG version compatibility, PG17 image availability in the mirror, storage size, instances (1.2).
28. **Kasten**: everything in Appendix A (policy schema, CSI snapshot support, consistency level, restore test, RTO).
29. Whether `twenty-docker-data` PVC holds anything that must be backed up.

## Platform / operations
30. Failures before the script can reach Twenty (Twenty down, bad env) cannot create a run record: they appear only as failed Jobs/pods (3 kept per CronJob). Alert on failed Jobs.
31. CronJobs run every minute (each creates a pod); check cluster limits on job/pod churn and the history limits.
32. `crm-scripts` is one ConfigMap holding all scripts and the fixture (size is far below the 1 MiB limit; keep it that way).
33. Stage 2 specifics on the production GitLab, e.g. which group, who owns the token, what happens when a customer is offboarded (labels remain; today status does not drive anything: **[decide]** sync only `Onboarded` customers? move to Offboarded automatically when all tenants are inactive?).

---

# Appendix A - Kasten K10 backup of the Twenty database

**What exists**: `chart/twenty-crm/templates/kasten-policy.yaml`, values block `kasten:` in `values.yaml` (`enabled: false`).
It renders ONE K10 `Policy` (`config.kio.kasten.io/v1alpha1`) that selects the whole application namespace
(`k10.kasten.io/appNamespace`) = all three PVCs + manifests, runs a `backup` (local snapshot) and, if `exportProfile` is set, an
`export` (copy to the location profile). **[draft]**: the K10 CRDs are not installed on CRC, so it has only been rendered with
`helm template`, never applied. Check the Policy schema against the K10 version in the target cluster before enabling.

PVCs in the namespace (all are in scope):

| PVC | Content | Criticality |
|-----|---------|-------------|
| `twenty-db-1` (CNPG) | PostgreSQL data + WAL: **all CRM data** | must be backed up |
| `twenty-server` | uploaded files / local storage of the server | should be backed up |
| `twenty-docker-data` | upstream chart data volume | check whether it holds anything worth keeping |

### Steps
- [ ] **[value]** K10 is installed in the target cluster; note its namespace (default `kasten-io`) -> `kasten.policyNamespace`.
- [ ] **[value]** Create/identify a K10 **location Profile** (object storage: S3/Ceph/MinIO, bucket, credentials, internal CA if any)
      and put its name in `kasten.exportProfile` (+ `exportProfileNamespace`). Without it only local snapshots exist, which die with the cluster/storage.
- [ ] **[value]** Profile credentials as a SealedSecret (never in git).
- [ ] **[value]** `kasten.frequency` / `subFrequency` (time window) and `retention` per the platform's backup policy (RPO/RTO). Defaults: daily 02:00, keep 7 daily / 4 weekly / 6 monthly.
- [ ] **[value]** The StorageClass of the three PVCs supports **CSI snapshots** and a `VolumeSnapshotClass` exists and is annotated for K10
      (`k10.kasten.io/is-snapshot-class: "true"`). CRC uses the hostpath provisioner: snapshots there are untested.
- [ ] **[decide]** Consistency level of the DB backup:
  - (a) *crash-consistent snapshot* (what the draft does): Postgres recovers via WAL replay; usually fine, no PITR.
  - (b) *application-consistent*: K10 pre/post hook (Kanister blueprint) that runs `CHECKPOINT` or a CNPG-native backup before the snapshot.
  - (c) *CNPG-native backups* (`ScheduledBackup` + barman object store / `volumeSnapshot` method; the CRDs `backups.postgresql.cnpg.io`, `scheduledbackups.postgresql.cnpg.io` exist) in addition to K10: gives PITR. Probably the best second layer; K10 then protects the namespace, CNPG protects the DB.
- [ ] **[decide]** The K10 Policy lives in `kasten-io` (draft) or the app namespace? The Argo `AppProject` must allow that destination, and Argo needs RBAC for `config.kio.kasten.io` Policies.
- [ ] Enable: `kasten.enabled=true` in the environment values file (not in `values.yaml`). Sync wave `3`.
- [ ] The `Policy` kind must exist before sync (CRD installed) or the Application errors: install K10 first or use `SkipDryRunOnMissingResource=true`.
- [ ] **Restore test (mandatory before relying on it)**: restore into a scratch namespace from (1) a local restore point and (2) the exported one; start CNPG from the restored PVC; log in to Twenty and check companies/people/tenants are there. Time it and write the RTO here: ______
- [ ] First scheduled run shows *Success* in the K10 dashboard and the CNPG pod stays healthy during the snapshot.
- [ ] Alerting on K10 backup failures (K10 reports / metric `catalog_actions_count{status="failed"}`).

**Known gaps of the draft**
- No hooks/blueprint (decide (b)) and no PITR (decide (c)).
- Redis is a cache without PVC: nothing to back up.
- The `twenty-tokens` secret (app secret + encryption key) is part of the namespace backup; without the encryption key, restored encrypted fields are unreadable. It must also exist in the SealedSecret source of truth.
- Tenant/namespace/user data from the Ops portal and sign-ups can be re-created by the jobs; the CRM-owned data (companies, status, notes, links, custom Twenty configuration) cannot: that is what the backup protects.
