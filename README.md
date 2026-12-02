# Twenty CRM on OpenShift (CRC test instance)

Twenty **v2.65.0** (tag `twenty/v2.65.0`, commit `3e8fd89`), umbrella Helm chart around the unmodified upstream chart.
URL: https://twenty.apps-crc.testing (edge TLS Route).

## Layout
```
chart/twenty-crm/
  Chart.yaml, values.yaml (prod-like), values-crc.yaml (CRC overrides), UPSTREAM.md
  charts/twenty/      vendored upstream chart (unmodified; tests/ omitted)
  templates/          Secret, CNPG Cluster, Redis, Route  (Argo sync waves -3,-2,-1,+1)
scripts/vendor.sh     replace charts/twenty from a new upstream tag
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
Env: `GITLAB_URL`, `GITLAB_GROUP`, `GITLAB_TOKEN`, `TWENTY_URL` (internal), `TWENTY_PUBLIC_URL`, `TWENTY_API_KEY`, `LABEL_PREFIX`, `LABEL_COLOR`, `GITLAB_CA_BUNDLE`, `TWENTY_CA_BUNDLE`.
(Script lives in the chart because `.Files.Get` cannot read outside it.)

**Status, logs and \"Sync now\" inside Twenty** (no OpenShift UI needed): custom object **GitLab sync run** (sidebar).
Every run writes a record: status (Requested/Running/Success/Failed), trigger (Manual/Schedule), start/finish, duration, customers, issues seen, changes, errors, full log, **Raw log** (every HTTP call with status/ms, retries/429s, full tracebacks, pod name; no tokens), history: last 200.
**To sync now: open GitLab sync runs -> + New -> Save** (a new record defaults to status Requested); within ~1 minute it turns Running -> Success/Failed with the log. Several requests at once are served by one run.
The object and fields were created via the metadata API (`POST /rest/metadata/objects` + `/fields`; not in Helm, so recreate on a fresh Twenty: object `gitlabSyncRun`; fields status SELECT, trigger SELECT, startedAt/finishedAt DATE_TIME, durationSeconds/customers/issuesSeen/changes/errors NUMBER, log TEXT, rawLog TEXT).
Not a Twenty *app* (front components / logic functions): that needs the Node build/publish toolchain and, for a real button, a service with Kubernetes RBAC. A command-menu button via a Twenty app is a possible later upgrade.

Crashes before the script can reach Twenty (bad env/config, Twenty down) cannot create a record: see the failed Job/pod logs in OpenShift (`oc logs job/<name> -n twenty-crm`).

**Deploy**: `gitlabSync.enabled=true` (values-crc.yaml): CronJob ticks every minute (`--tick`; real sync every `intervalMinutes`=10 or on request; `concurrencyPolicy: Forbid`), sync-wave 2, restricted SCC, script from ConfigMap.
Create the secret once (never in values): `oc create secret generic gitlab-sync -n twenty-crm --from-literal=GITLAB_TOKEN=... --from-literal=TWENTY_API_KEY=...`.
Image `registry.access.redhat.com/ubi9/python-312-minimal` must be mirrored for air-gap. Internal GitLab CA: ConfigMap with key `ca-bundle.crt`, set `gitlabSync.caConfigMap`.

**Token**: GitLab group/personal access token with scope `api` and at least Developer role on the group (labels: group Developer+, issue edit: project Reporter+). Twenty: API key.

**Failure modes**
- Typing a *new* label name into an issue creates a **project** label that shadows/blocks the group label. Pick from the dropdown. Fix: delete the project label, rerun.
- Two companies with the same `gitlabLabel`: second is skipped, error logged, exit 1.
- Humans editing the block: overwritten on the next run (10 min); GitLab keeps description history. A damaged block (deleted start/end marker, duplicated, moved) is repaired, text outside the block is kept. Lost cause: someone also deletes the customer labels (then the block is intentionally removed).
- Any HTTP/API error -> logged, exit non-zero, CronJob marked failed (retry next run; `backoffLimit: 0`).
- Issues in archived/ moved projects or without edit permission fail the PUT and are reported.

## Open TODOs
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
