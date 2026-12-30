#!/usr/bin/env bash
# Deploy orbbits job: package the Lambdas, apply Terraform, upload the site, run the first sync.
#
#   infra/deploy.sh            everything (Terraform shows its plan and asks before changing AWS)
#   infra/deploy.sh site       build and deploy both editions' assets and page renderers
#
# Needs: AWS credentials, Terraform, Python 3.11 or newer (set PYTHON to choose one), Node.
# The frontend repo is expected beside this one (../remotework) unless FRONTEND_DIR is set.
set -euo pipefail

BACKEND_DIR="$(cd "$(dirname "$0")/.." && pwd)"
FRONTEND_DIR="${FRONTEND_DIR:-$BACKEND_DIR/../remotework}"
TF_DIR="$BACKEND_DIR/infra/terraform"
BUILD_DIR="$BACKEND_DIR/.local/build"
PYTHON="${PYTHON:-python3}"

tf_output() { terraform -chdir="$TF_DIR" output -raw "$1"; }

deploy_infra() {
  echo "==> Packaging Lambdas"
  "$PYTHON" "$BACKEND_DIR/infra/package.py"
  echo "==> Applying Terraform (review the plan before answering yes)"
  terraform -chdir="$TF_DIR" init -input=false >/dev/null
  terraform -chdir="$TF_DIR" apply
}

# Both editions build into the same folders of the frontend repo, so each is copied out in turn.
build_edition() {
  local region="$1" suffix="$2"
  local package="$BUILD_DIR/pages$suffix.zip"
  echo "==> Building the site ($region)"
  (cd "$FRONTEND_DIR" && VITE_REGION="$region" npm run build)
  mkdir -p "$BUILD_DIR"
  rm -rf "$BUILD_DIR/site$suffix" "$package"
  cp -R "$FRONTEND_DIR/build" "$BUILD_DIR/site$suffix"
  (cd "$FRONTEND_DIR/.svelte-kit/lambda" &&
    "$PYTHON" -m zipfile -c "$package" handler.mjs manifest.js package.json server shells)
}

build_sites() {
  (cd "$FRONTEND_DIR" && npm ci)
  build_edition uk ""
  build_edition mu "-mu"
}

upload_assets() {
  local folder="$1" bucket="$2"
  # Upload referenced bundles before changing the renderer. Older bundles remain available
  # while edge caches and open browser tabs still refer to them.
  aws s3 sync "$folder/_app/immutable" "s3://$bucket/_app/immutable" \
    --cache-control "public, max-age=31536000, immutable"
}

upload_all_assets() {
  upload_assets "$BUILD_DIR/site" "$(tf_output site_bucket)"
  upload_assets "$BUILD_DIR/site-mu" "$(tf_output mu_site_bucket)"
}

upload_site() {
  local folder="$1" bucket="$2" distribution="$3"
  upload_assets "$folder" "$bucket"

  echo "==> Uploading public site files to s3://$bucket"
  aws s3 sync "$folder" "s3://$bucket" --delete \
    --exclude "_app/immutable/*" --cache-control "no-cache"

  echo "==> Refreshing CloudFront"
  aws cloudfront create-invalidation --distribution-id "$distribution" --paths "/*" >/dev/null
}

upload_sites() {
  upload_site "$BUILD_DIR/site" "$(tf_output site_bucket)" "$(tf_output distribution_id)"
  upload_site "$BUILD_DIR/site-mu" "$(tf_output mu_site_bucket)" "$(tf_output mu_distribution_id)"
}

# Build a region's board if it has none yet.
first_sync() {
  local region="$1" prefix="$2" data_bucket function
  data_bucket="$(tf_output data_bucket)"
  function="$(tf_output sync_function)"
  if aws s3api head-object --bucket "$data_bucket" --key "${prefix}data/board.json" >/dev/null 2>&1; then
    return
  fi
  echo "==> Running the first sync for $region (a few minutes)"
  aws lambda invoke --function-name "$function" --cli-binary-format raw-in-base64-out \
    --payload "{\"region\":\"$region\"}" --cli-read-timeout 910 /dev/stdout
  echo
}

case "${1:-all}" in
  site)
    build_sites
    upload_all_assets
    terraform -chdir="$TF_DIR" apply -target=aws_lambda_function.pages -target=aws_lambda_function.pages_mu
    upload_sites
    ;;
  all)
    build_sites
    # nothing to upload to before the very first apply
    if tf_output mu_site_bucket >/dev/null 2>&1; then
      upload_all_assets
    fi
    deploy_infra
    first_sync uk ""
    first_sync mu "mu/"
    upload_sites
    echo "==> Live at $(tf_output site_url) and $(tf_output mu_site_url)"
    ;;
  *) echo "usage: $0 [all|site]" >&2; exit 2 ;;
esac
