# Upstream
- Repo: https://github.com/twentyhq/twenty
- Path: packages/twenty-docker/helm/twenty
- Tag: twenty/v2.65.0
- Commit: 3e8fd895ef43b9b81a8b09bbd970ff4700a2e63d
- Vendored files are unmodified except the upstream `tests/` dir (helm-unittest) is omitted.
- Upgrade: `scripts/vendor.sh <tag>` replaces the folder; then bump image.tag in values.yaml.
