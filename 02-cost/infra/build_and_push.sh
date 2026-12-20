#!/usr/bin/env bash
# Build the cost_lab image and push it to Artifact Registry.
#   BUILDER=cloudbuild (default, no local Docker needed) | docker
#   IMAGE_TAG defaults to the current git short SHA (+ "-dirty" if the tree has changes).
# Writes the pushed image reference to infra/.state/image.txt for run_governed.sh.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
trap 'on_error $LINENO' ERR

BUILDER="${BUILDER:-cloudbuild}"
REPO_ROOT="$(cd "$MODULE_DIR/.." && pwd)"

log "Preflight"
require_tools gcloud
[ "$BUILDER" = docker ] && require_tools docker
require_config

tag="${IMAGE_TAG:-$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || echo latest)}"
if [ -z "${IMAGE_TAG:-}" ] && [ -n "$(git -C "$REPO_ROOT" status --porcelain 2>/dev/null)" ]; then
  tag="${tag}-dirty"
fi
IMAGE_REF="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/${IMAGE_NAME}:${tag}"
ok "image: $IMAGE_REF"

log "Artifact Registry repository $AR_REPO"
if exists artifacts repositories describe "$AR_REPO" --location="$REGION"; then
  skip "repository $AR_REPO"
else
  gcloud artifacts repositories create "$AR_REPO" --repository-format=docker \
    --location="$REGION" --description="02-cost lab images" --labels=lab=cost-lab \
    --project="$PROJECT_ID"
  record_created "ar-repo:$AR_REPO"; ok "repository $AR_REPO"
fi

log "Build and push ($BUILDER)"
# Secrets never enter the build context: see /.dockerignore (.env, keys, results, .venv).
[ -f "$REPO_ROOT/.dockerignore" ] || die "missing $REPO_ROOT/.dockerignore; refusing to build"
if [ "$BUILDER" = cloudbuild ]; then
  gcloud builds submit "$REPO_ROOT" --config="$INFRA_DIR/cloudbuild.yaml" \
    --substitutions="_IMAGE=${IMAGE_REF}" --region="$REGION" --project="$PROJECT_ID"
else
  gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet
  docker build -f "$MODULE_DIR/Dockerfile" -t "$IMAGE_REF" "$REPO_ROOT"
  docker push "$IMAGE_REF"
fi

mkdir -p "$(dirname "$IMAGE_FILE")"
echo "$IMAGE_REF" > "$IMAGE_FILE"
log "Pushed $IMAGE_REF"
echo "  Next: 02-cost/infra/run_governed.sh normal"
