# Task: Stage 4 – make the CRM production-ready and fully GitOps

## Context
Read README.md first. Today `scripts/twenty_schema.py` and `scripts/twenty_views.py` are run by hand. Production is
an air-gapped OpenShift with Argo CD, CNPG, internal GitLab (internal CA) and our own secret tooling.
Goal: after day 0, every change (schema, jobs, config, Twenty upgrades) goes through a Git merge and Argo CD applies it.
Build and test everything on CRC with a new `values-prod.yaml` that stays as close to prod as CRC allows.
Same rules as before: stdlib-only Python, umbrella chart only, vendored chart untouched.

## Part 1 – Schema as code, applied by Argo CD
1. Move `twenty_schema.py` and `twenty_views.py` into `chart/twenty-crm/files/` (they import crmlib; keep
   thin wrappers in `scripts/` for laptop use).
2. **Complete the spec:** add the stage 2 Company fields (`gitlabLabel`, `syncToGitlab`, `gitlabIssues`) so a
   fresh workspace gets everything from the job. Nothing may still require a manual UI step except day 0 below.
3. **Turn "create if missing" into a reconciler** with these rules – they matter more than the code:
   | Change in Git | Job does |
   |---|---|
   | new object / field / relation | create |
   | label, description, icon, select-option label/color, new select option | update in place |
   | field or object removed from the spec | nothing, report it as "orphaned" |
   | field listed in `RETIRED` | deactivate (keep data); delete only with `delete: True` on that entry |
   | select option removed | refuse, fail the run with a clear message (it can wipe values) |
   | API name change (`name`) | refuse – renames break the jobs; add a new field + migrate instead |
   | fields created in the UI, not in Git | leave alone, list as "drift" in the run record |
   Check Twenty's metadata API for how to deactivate a field before relying on it.
   `--dry-run` prints the plan. Every run writes a `syncRun` with a new jobType `SCHEMA` (add the option).
4. **Views are seeded, not reconciled:** people customise views in the UI. Keep today's "create if missing by name".
5. **Bootstrap Job** `crm-bootstrap`: Argo hook `Sync` with `sync-wave: "1"` and
   `hook-delete-policy: BeforeHookCreation`, runs schema then views. Server/DB/Redis must be healthy before it
   (they sit in earlier waves – verify the upstream server Deployment lands in a wave before 1), the CronJobs stay
   in wave 2, so a failed schema run blocks the sync before the jobs change. The job runs on every sync; it must
   be idempotent (second run: zero changes) and finish in under a minute.
   If the API key secret doesn't exist yet (`optional: true` on the secretKeyRef), log "waiting for day-0 API key"
   and exit 0 so a fresh install doesn't show a failed sync.
6. Test on CRC: wipe the namespace, install from scratch, do day 0, confirm one sync brings the full schema and views;
   then add a test field in Git, sync, see it appear; retire it, sync, see it deactivated; try removing a select option
   and see the sync fail with the message.

## Part 2 – Day 0 (the only manual step; document it)
1. Argo installs the stack. 2. Admin opens the Route, signs up, creates the workspace.
3. Admin creates a role "Automation" (only the objects the jobs need, if Twenty's roles allow that) and an API key
   on it with an expiry (1 year), stores it in the secret tooling as `twenty-api` / `TWENTY_API_KEY`.
4. Next sync (or a manual refresh) runs the bootstrap job. Write this as a numbered runbook in README.
Also: a `docs/api-key-rotation.md` – how to rotate the key and the other tokens without downtime.

## Part 3 – Production values and hardening
- `values.yaml` must be safe as a default: `secrets.create: false`; the placeholder secret only in `values-crc.yaml`.
  All secrets (`twenty-tokens`, `twenty-api`, `gitlab-sync`, `google-forms-sync`, `ops-portal-sync`) come
  from outside the chart; rename `twentyApiSecret` default to `twenty-api` and stop reusing `gitlab-sync`.
- Images: pin every image by digest (twenty, cnpg postgresql, redis, both ubi9 python images – no `:latest`).
  Write `docs/image-mirror.md`: the full image list incl. the hardcoded `postgres:16-alpine` init image, an
  `oc-mirror`/`skopeo` example, and an `ImageTagMirrorSet`/`ImageDigestMirrorSet` example so no chart patch is needed.
- Backups: CNPG barman backups to S3-compatible object storage (`backup.*` values, ScheduledBackup daily, 14 days
  retention) and switch Twenty file storage to `STORAGE_TYPE=s3` on the same object store (behind a value) so DB and
  attachments share one backup story. Test with MinIO on CRC, including a restore into a new Cluster.
- Upgrades: document the flow (vendor script -> bump digest -> MR -> Argo). Add an optional PreSync CNPG `Backup`
  hook behind `backup.beforeSync`. Provide the Argo CD Lua health check for CNPG `Cluster` and `Backup` so Argo can
  wait on them.
- NetworkPolicies behind a value: default deny in the namespace; allow router -> server; server/worker -> db, redis;
  jobs -> server, GitLab, Ops portal, proxy; CNPG operator -> db.
- Alerting: a PrometheusRule for failed or stuck CronJobs (no successful run for 3x the interval).
- `argocd/application-prod.yaml` pointing at our internal GitLab repo with `values-prod.yaml`.

## Done when
A from-scratch install on CRC with `values-prod.yaml` + day 0 results in the full CRM (schema, views, all jobs green)
with no further manual steps, a schema change ships via Git alone, backup + restore are proven, and README's
"open items" list only contains things that need people (egress approval for Google, Ops portal auth).
