#!/usr/bin/env bash
# Deploy orbbits job: package the Lambdas, apply Terraform, upload the site, run the first sync.
#
#   infra/deploy.sh            everything (Terraform shows its plan and asks before changing AWS)
#   infra/deploy.sh site       build and deploy frontend assets and the page renderer
#
# Needs: AWS credentials, Terraform, Python 3, Node. The frontend repo is expected beside this one
# (../remotework) unless FRONTEND_DIR is set.
set -euo pipefail

BACKEND_DIR="$(cd "$(dirname "$0")/.." && pwd)"
FRONTEND_DIR="${FRONTEND_DIR:-$BACKEND_DIR/../remotework}"
TF_DIR="$BACKEND_DIR/infra/terraform"
PYTHON="${PYTHON:-python3}"

tf_output() { terraform -chdir="$TF_DIR" output -raw "$1"; }

deploy_infra() {
  echo "==> Packaging Lambdas"
  "$PYTHON" "$BACKEND_DIR/infra/package.py"
  echo "==> Applying Terraform (review the plan before answering yes)"
  terraform -chdir="$TF_DIR" init -input=false >/dev/null
  terraform -chdir="$TF_DIR" apply
}

build_site() {
  local package="$BACKEND_DIR/.local/build/pages.zip"
  echo "==> Building the site"
  (cd "$FRONTEND_DIR" && npm ci && npm run build)
  mkdir -p "$(dirname "$package")"
  (cd "$FRONTEND_DIR/.svelte-kit/lambda" &&
    "$PYTHON" -m zipfile -c "$package" handler.mjs manifest.js package.json server shells)
}

upload_assets() {
  local bucket="$1"
  # Upload referenced bundles before changing the renderer. Older bundles remain available
  # while edge caches and open browser tabs still refer to them.
  aws s3 sync "$FRONTEND_DIR/build/_app/immutable" "s3://$bucket/_app/immutable" \
    --cache-control "public, max-age=31536000, immutable"
}

upload_site() {
  local bucket distribution
  bucket="$(tf_output site_bucket)"
  distribution="$(tf_output distribution_id)"
  upload_assets "$bucket"

  echo "==> Uploading public site files to s3://$bucket"
  aws s3 sync "$FRONTEND_DIR/build" "s3://$bucket" --delete \
    --exclude "_app/immutable/*" --cache-control "no-cache"

  echo "==> Refreshing CloudFront"
  aws cloudfront create-invalidation --distribution-id "$distribution" --paths "/*" >/dev/null
}

first_sync() {
  local data_bucket function
  data_bucket="$(tf_output data_bucket)"
  function="$(tf_output sync_function)"
  if aws s3api head-object --bucket "$data_bucket" --key data/board.json >/dev/null 2>&1; then
    return
  fi
  echo "==> Running the first sync (about a minute)"
  aws lambda invoke --function-name "$function" --cli-read-timeout 330 /dev/stdout
  echo
}

case "${1:-all}" in
  site)
    build_site
    upload_assets "$(tf_output site_bucket)"
    terraform -chdir="$TF_DIR" apply -target=aws_lambda_function.pages
    upload_site
    ;;
  all)
    build_site
    if bucket="$(tf_output site_bucket 2>/dev/null)" && [ -n "$bucket" ]; then
      upload_assets "$bucket"
    fi
    deploy_infra
    first_sync
    upload_site
    echo "==> Live at $(tf_output site_url)"
    ;;
  *) echo "usage: $0 [all|site]" >&2; exit 2 ;;
esac
