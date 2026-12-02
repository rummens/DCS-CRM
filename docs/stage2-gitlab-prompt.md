# Task: Stage 2 – link Twenty customers to GitLab epics (one-way sync job)

## Context
Twenty v2.65.0 runs on CRC in namespace `twenty-crm`, deployed by the umbrella chart in `chart/twenty-crm/`.
Customers are Twenty Companies with a custom text field `gitlabLabel`.
Goal: on every GitLab epic, it is obvious which customers need it, with a clickable link to each customer in Twenty.
Hard rule: **no epic data is copied into Twenty.** Twenty is the source of customers; GitLab is the source of epics.
Test target: my GitLab.com test group (Ultimate trial). Prod later: self-managed GitLab Ultimate, air-gapped.

## Design (agreed)
1. **Labels, not scoped labels.** Use `customer/<slug>` (single slash). Scoped labels (`customer::x`) are
   mutually exclusive, so an epic could only carry one customer. Migrate the three seeded `gitlabLabel` values.
2. **Twenty → GitLab labels.** For each Company: if `gitlabLabel` is empty, set it to `customer/<slugified name>`.
   Once set, never change it (it's the stable key; renaming a company only updates the label description).
   Ensure a **group label** with that name exists in the configured top-level group; description =
   `<Company name> – <Twenty URL of the company>`; one fixed color for all customer labels.
   Never delete labels. Companies without a decision (Twenty's demo companies) get skipped via a boolean
   field `syncToGitlab` on Company (default false; set true for the three test customers).
3. **GitLab epic → CRM link field.** A group-level custom field `CRM` (type: Text, on Epic) holds the
   Twenty URLs of all customers whose label is on the epic, space-separated (max 1024 chars; if over, write
   as many as fit and log a warning). Only the job writes this field; it overwrites it every run.
   First, check whether GitLab renders a URL in a text custom field as a clickable link. If not, stop and
   tell me – fallback is a managed block in the epic description between `<!-- crm:start -->`/`<!-- crm:end -->`.
4. **Back-link in Twenty without copying.** Add a Links field `gitlabEpics` on Company, set by the job to the
   group epic list filtered by that label (URL only, no epic data).

## Implementation
- Python 3, **standard library only** (urllib, json) so it runs on a plain UBI python image in an air-gapped
  cluster with no pip. One file, `sync/gitlab_crm_sync.py`, idempotent, `--dry-run` flag that prints the plan.
- GitLab: GraphQL for work items/epics and custom field values; REST is fine for group labels. Read the current
  GitLab GraphQL reference for work item custom fields – don't guess mutation names.
- Twenty: REST API with an API key. Page through all companies.
- Config via env: GITLAB_URL, GITLAB_GROUP, GITLAB_TOKEN, TWENTY_URL (internal service, for API),
  TWENTY_PUBLIC_URL (route, for links), TWENTY_API_KEY, CUSTOM_FIELD_NAME=CRM, LABEL_PREFIX=customer/.
  TLS: honour a custom CA bundle via env (prod GitLab uses an internal CA).
- Logging: one line per change (label created/updated, epic field updated), summary at the end, non-zero exit on errors.
- Rate limits: back off on HTTP 429.

## Deployment (extend the umbrella chart, don't touch the vendored chart)
- `templates/gitlab-sync-cronjob.yaml` behind `gitlabSync.enabled` (default false; true in values-crc.yaml):
  CronJob every 10 min, `concurrencyPolicy: Forbid`, script mounted from a ConfigMap built with `.Files.Get`,
  image as a value (default a UBI9 python-3.x minimal image, to be mirrored), restricted-v2, small resources.
- Secret `gitlab-sync` (GITLAB_TOKEN, TWENTY_API_KEY) created manually, referenced by name; never in values.
- Argo CD sync wave after the server.

## Test plan (run against my GitLab.com test group)
1. Ask me for: group path, a token (scope `api`), and confirm the `CRM` custom field exists (create it via
   GraphQL if possible, otherwise give me the UI steps).
2. Create 3 test epics: one with no customer, one with `customer/flight-ops`, one with
   `customer/flight-ops` + `customer/ground-systems`.
3. `--dry-run`, show me the plan, then a real run locally, then via the CronJob (`oc create job --from=cronjob/...`).
4. Verify: labels exist with descriptions; `CRM` field correct on all three epics; removing a label clears the
   URL on the next run; renaming a company updates the label description only; `gitlabEpics` link in Twenty
   opens the filtered list. Second run makes zero changes.
5. Update README.md (stage 2 section: design, config, token scopes needed, failure modes).
