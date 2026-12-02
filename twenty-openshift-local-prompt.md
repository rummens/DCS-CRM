# Task: Deploy Twenty CRM on my OpenShift Local (CRC) as a test instance

## Context
I'm evaluating Twenty (open-source CRM, AGPL) to track internal customers of our container platform.
Production target: air-gapped OpenShift, deployed via GitOps (Argo CD), Postgres via CloudNativePG.
This local test should mirror that setup as closely as CRC allows, so the manifests can move to Git later.
Stage 2 (not now) will connect it to GitLab.com via labels — keep that in mind for the data model.

## Rules
- Use `oc` against the current CRC context. Confirm with `oc whoami --show-server` first; stop if it isn't CRC.
- Never poll a status more than 3 times. Use `oc wait --for=... --timeout=...` or sleep inside one bash call.
- Don't guess Twenty's config. Read the official self-hosting docs and the `docker-compose.yml` + `.env.example`
  in github.com/twentyhq/twenty for the latest stable release, and derive env vars, commands, ports and volumes from those.
- Pin the image to that exact release tag, never `latest`.

## Step 1 — Inventory and cleanup (ask before deleting)
CRC has leftovers from earlier work. Check:
- Projects not created by OpenShift itself (ignore `openshift-*`, `kube-*`, `default`, `hostpath-provisioner`)
- Operators installed via OLM (Subscriptions, CSVs) and their CRs
- Bound PVs/PVCs that eat disk, failed/crashlooping pods cluster-wide
- Node capacity: `oc adm top node` and CRC memory/CPU config (`crc config view`)
Show me a short table: what it is, why it looks like leftover, proposed action. Wait for my OK before deleting anything.
If CRC has under ~12 GB RAM, tell me the `crc config set memory` command instead of continuing.

## Step 2 — Postgres
- If the CloudNativePG operator is already installed, use a single-instance `Cluster` CR.
- If not, ask me: install CNPG (closer to prod) or use a plain Postgres StatefulSet (lighter). Default to CNPG.
- Create the database and user Twenty expects; Twenty-required Postgres extensions (if any) must be handled.

## Step 3 — Twenty
- Namespace: `twenty-crm`. Base: the **official** chart at `packages/twenty-docker/helm/twenty` in github.com/twentyhq/twenty
  (not published to a Helm repo; ignore the community AMecea chart). Structure:
  - Vendor the official chart, copied from the git tag of the release you pin, into `chart/twenty-crm/charts/twenty/`.
    Record the source tag + commit in `chart/twenty-crm/UPSTREAM.md`. Do NOT edit vendored files — upgrades = replace the folder.
  - Our umbrella chart `chart/twenty-crm/` depends on it via `file://charts/twenty` and adds only what upstream lacks:
    OpenShift Route, CNPG `Cluster` CR (behind `postgres.cnpg.enabled`), ServiceAccount/SCC binding if needed, and anything
    else you find missing. Configure everything else through subchart values.
  - First, read upstream's `values.yaml` and templates and give me a short gap list: what it covers, what we add, and
    anything that can't be done without patching (e.g. no external-DB option, hardcoded securityContext, Ingress only).
    If a patch is unavoidable, keep it as a `.patch` file applied by a script, never hand-edits — and ask me first.
  - Upstream's `appVersion` is known to lag (pointed at v1.14 while Twenty was on v2.x). Always set `image.tag` explicitly.
  - `values.yaml` = production-like defaults (image registry/repo/tag as values so we can point at our mirror),
    `values-crc.yaml` = CRC overrides (hostname, resources, storage class).
  - Pass `helm lint` and `helm template` cleanly before installing.
  - Install with `helm upgrade --install twenty chart/twenty-crm -n twenty-crm --create-namespace -f chart/twenty-crm/values-crc.yaml`.
  - Must render without `lookup` or other cluster-dependent functions, so Argo CD can render it offline later.
  - Use helm hooks only where needed (e.g. DB migration Job if the docs recommend running migrations separately).
- Components: Redis, Twenty server, Twenty worker (same image, worker command from compose). Worker must not crash
  on missing Redis — order startup with readiness, not sleeps.
- Secrets (APP_SECRET, DB password): chart supports `existingSecret` (prod will use our secret tooling).
  For CRC, create the Secret once with `oc create secret` before install. Never put real values in values files.
- Local file storage on a PVC mounted by server and worker.
- Route: edge TLS on `twenty.apps-crc.testing`; set SERVER_URL to match.
- Disable telemetry and any outbound calls that the env vars allow (we'll run disconnected in prod). List the ones you couldn't disable.
- SCC: try `restricted-v2` first. Only if a pod fails because of UID/permissions, create a dedicated ServiceAccount with
  `anyuid`, and write down exactly which container needed it and why. That justification goes to our security team.
- Requests/limits sized for CRC, liveness/readiness probes on all containers.

## Step 4 — Smoke test
- Pods healthy, migrations finished (check server logs once, not in a loop).
- Create the first workspace/admin via the UI flow or API — tell me if a manual browser step is needed.
- Create an API key and test the REST API: create, list, update, delete a Company with curl.
- Add a custom text field `gitlabLabel` on Company (via the metadata API if possible, otherwise tell me the UI clicks).
- Seed 3 test companies (e.g. "Flight Ops", "Ground Systems", "MRO Analytics") with `gitlabLabel` set to
  `customer::flight-ops` etc., each with one focal-point Person and one Note.

## Step 5 — Hand-off
Write `README.md` with: architecture (pods, PVCs, secrets), the values reference, how to deploy from scratch
with Helm, how to tear down completely (`helm uninstall` plus PVCs/CNPG leftovers),
the SCC findings, outbound-traffic findings, upgrade notes (how migrations run), and open issues.
End with a one-paragraph summary: what works, what didn't, what you'd change before this goes into Argo CD.
