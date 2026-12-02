#!/bin/sh
# Usage: scripts/vendor.sh twenty/v2.65.0   -> replaces chart/twenty-crm/charts/twenty
set -e
TAG=${1:?tag}; T=$(mktemp -d)
git clone -q --depth 1 --branch "$TAG" https://github.com/twentyhq/twenty "$T/t"
rm -rf chart/twenty-crm/charts/twenty
cp -r "$T/t/packages/twenty-docker/helm/twenty" chart/twenty-crm/charts/twenty
rm -rf chart/twenty-crm/charts/twenty/tests
echo "Update UPSTREAM.md: tag=$TAG commit=$(git -C "$T/t" rev-parse HEAD)"
