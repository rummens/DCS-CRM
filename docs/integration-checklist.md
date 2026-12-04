# Integration checklist (CRC test -> final environment)

For the agent/person who moves this chart into the real GitOps environment. Everything here was built and tested on
CRC (OpenShift Local) with placeholder values. Each section lists what is drafted, what is **unverified**, and the
real values that must be supplied. Tick items off in this file as they are done. Wider open items: `README.md` > Open TODOs.

Legend: **[draft]** written but never run against the real thing, **[value]** a real value is needed, **[decide]** a human decision.

---

## 1. Kasten K10 backup of the Twenty database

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
- [ ] **[value]** Profile credentials as a SealedSecret (never in git), same pattern as the other secrets.
- [ ] **[value]** `kasten.frequency` / `subFrequency` (time window) and `retention` per the backup policy (RPO/RTO) of the platform. Defaults: daily 02:00, keep 7 daily / 4 weekly / 6 monthly.
- [ ] **[value]** StorageClass of the three PVCs supports **CSI snapshots** and a `VolumeSnapshotClass` exists and is annotated for K10
      (`k10.kasten.io/is-snapshot-class: "true"`). On CRC the hostpath provisioner is used: snapshots there are untested.
- [ ] **[decide]** Consistency level of the DB backup:
  - (a) *crash-consistent snapshot* (what the draft does): Postgres recovers via WAL replay; usually fine, no PITR.
  - (b) *application-consistent*: K10 pre/post hook (Kanister blueprint) that runs `CHECKPOINT` or a CNPG-native backup before the snapshot.
  - (c) *CNPG-native backups* (`ScheduledBackup` + barman object store / `volumeSnapshot` method; CRDs `backups.postgresql.cnpg.io`, `scheduledbackups.postgresql.cnpg.io` already exist) in addition to K10: gives PITR. Probably the best second layer; K10 then protects the namespace, CNPG protects the DB.
- [ ] **[decide]** Does the K10 Policy live in the app namespace or in `kasten-io`? The draft uses `kasten-io`: the Argo `AppProject` must allow that destination namespace, and the Argo user needs RBAC for `config.kio.kasten.io` Policies.
- [ ] Enable: `kasten.enabled=true` in the production values file (not in `values.yaml`). Sync wave is `3` (after the app).
- [ ] Argo CD: the `Policy` kind needs to be known to the cluster before sync (CRD installed) or the Application goes OutOfSync/error; install K10 first or add `SkipDryRunOnMissingResource=true` to the Application sync options.
- [ ] **Restore test (mandatory before relying on it)**: restore into a scratch namespace from (1) a local restore point, (2) the exported one; start the CNPG cluster from the restored PVC; log in to Twenty, check companies/people/tenants are present. Time it and write the RTO here.
- [ ] Verify the Policy shows *Success* in the K10 dashboard after the first scheduled run and that the CNPG pod stays healthy during the snapshot.
- [ ] Alerting: K10 backup failure -> notification channel (K10 reports/Prometheus metrics `catalog_actions_count{status="failed"}`).

**Known gaps of the draft**
- No hooks / blueprint (see decide (b)); no PITR (see (c)).
- Redis is a cache without PVC and is not restored meaningfully; nothing to back up there.
- The `secrets` (`twenty-tokens`: app secret + encryption key) are part of the namespace backup: without the encryption key, restored encrypted fields are unreadable. They must also exist in the SealedSecret source of truth.
- Tenant/namespace/user data imported from the Ops portal and sign-ups can be re-created by the jobs; the CRM-owned data (companies, status, notes, links) cannot: that is what the backup is really for.

---

## 2. Secrets to create in the real cluster (never in values)
- [ ] `twenty-tokens` (`accessToken`, `encryptionKey`) -> SealedSecret, `secrets.create=false`.
- [ ] `gitlab-sync`: `GITLAB_TOKEN`, `TWENTY_API_KEY` (group/service-account token, not a personal PAT; the Twenty API key = a dedicated, named key).
- [ ] `google-forms-sync`: `sa.json` (service account; sheet shared read-only with its e-mail).
- [ ] `ops-portal-sync`: `TOKEN` (+ optional `SESSION`) once the portal accepts token auth on `/tenants/` and `/namespaces/`.
- [ ] Kasten location profile credentials (section 1).

## 3. Values that differ in the real environment
- [ ] `route.host`, `twenty.server.env.SERVER_URL` (public URL), TLS/CA.
- [ ] `gitlabSync.gitlabUrl` / `.group` / `.caConfigMap` (self-managed GitLab, internal CA).
- [ ] `googleFormsSync.sheetId`, `.range`, `.columns` (real form headers), `.proxy` (egress to `oauth2.googleapis.com`, `sheets.googleapis.com`).
- [ ] `opsPortalSync.mode=http`, `.url`, `.caConfigMap`, `.prodLifecycles` (real lifecycle values that mean PROD).
- [ ] Image registry mirrors for all images (see README), `postgres:16-alpine` ITMS check.
- [ ] Job `schedule` / `intervalMinutes` per source.

## 4. One-time Twenty setup in the real workspace
- [ ] Run `scripts/twenty_schema.py`, then `scripts/twenty_views.py` against the real Twenty (needs a Twenty API key).
- [ ] Company fields from stage 2 (`gitlabLabel`, `syncToGitlab`, `gitlabIssues`) are not yet created by the schema script: add them or create by hand.
- [ ] Fill `sigla` / `costCenters` on Companies so tenants auto-link.
