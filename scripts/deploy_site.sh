#!/bin/sh
# Publish dist/site (scripts/site.py) to https://www.coderscantina.com/bad-font/.
#
# The coderscantina.com distribution sends every path to the S3 bucket first and
# falls back to the Nuxt app on 403 or 404, so the files only need to land under
# the bad-font/ prefix. S3 has no directory index: the page is also stored at the
# key "bad-font/", and "bad-font" holds a redirect to it.
set -eu
cd "$(dirname "$0")/.."

aws="aws --profile coderscantina --region eu-west-1"
bucket="s3://coderscantina-website"
distribution="E3UOC9EG1Z5G27"
site="dist/site"

[ -f "$site/index.html" ] || { echo "no $site, run: uv run scripts/site.py" >&2; exit 1; }

$aws s3 sync "$site" "$bucket/bad-font/" --delete --exclude "index.html" --exclude "*.woff2" \
  --cache-control "public, max-age=3600"
$aws s3 sync "$site" "$bucket/bad-font/" --exclude "*" --include "*.woff2" \
  --content-type "font/woff2" --cache-control "public, max-age=86400"

redirect="$(mktemp)"
trap 'rm -f "$redirect"' EXIT
printf '<!doctype html><meta charset="utf-8"><title>Bad</title><link rel="canonical" href="https://www.coderscantina.com/bad-font/"><meta http-equiv="refresh" content="0; url=/bad-font/">\n' >"$redirect"
for pair in "bad-font/index.html:$site/index.html" "bad-font/:$site/index.html" "bad-font:$redirect"; do
  $aws s3api put-object --bucket "${bucket#s3://}" --key "${pair%%:*}" --body "${pair#*:}" \
    --content-type "text/html; charset=utf-8" --cache-control "public, max-age=300" --query ETag --output text
done

$aws cloudfront create-invalidation --distribution-id "$distribution" --paths "/bad-font" "/bad-font/*" \
  --query "Invalidation.Id" --output text
echo "https://www.coderscantina.com/bad-font/"
