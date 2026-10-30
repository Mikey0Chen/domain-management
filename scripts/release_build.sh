#!/usr/bin/env sh
# Build (and optionally publish) the release images for the domain management system.
#
#   sh scripts/release_build.sh --version 1.0.0-rc.1 [--registry registry.example.internal/domains] \
#       [--commit <sha>] [--push] [--save-dir DIR] [--allow-dirty]
#
# The application server never builds: it pulls the digests recorded in dist/release-<version>.json
# and pins them in the deployment env file. Pinning by digest is what makes a rollback exact —
# point API_IMAGE/WEB_IMAGE at the previous release's digests and run compose up -d.
#
# --save-dir writes docker save archives together with SHA256SUMS and RELEASE.txt, so an air-gapped
# package can be verified and applied on arrival without the sender relaying anything by hand.
#
# Internal dependency sources are forwarded from the environment, so the same script works against
# an internal mirror or an air-gapped builder:
#   PYTHON_IMAGE, NODE_IMAGE, NGINX_IMAGE   base images from an internal registry mirror
#   PIP_INDEX_URL, PIP_TRUSTED_HOST         Python package index and its host
#   NPM_REGISTRY                            npm registry

set -eu

REPO_DIR=$(cd "$(dirname "$0")/.." && pwd)
cd "$REPO_DIR"

VERSION=""
REGISTRY=""
COMMIT=""
PUSH=no
SAVE_DIR=""
ALLOW_DIRTY=no

require_value() {
  if [ $# -lt 2 ]; then
    echo "release_build: $1 needs a value" >&2
    exit 2
  fi
}

while [ $# -gt 0 ]; do
  case "$1" in
    --version)
      require_value "$@"
      VERSION=$2
      shift 2
      ;;
    --registry)
      require_value "$@"
      REGISTRY=$2
      shift 2
      ;;
    --commit)
      require_value "$@"
      COMMIT=$2
      shift 2
      ;;
    --save-dir)
      require_value "$@"
      SAVE_DIR=$2
      shift 2
      ;;
    --push)
      PUSH=yes
      shift
      ;;
    --allow-dirty)
      ALLOW_DIRTY=yes
      shift
      ;;
    *)
      echo "release_build: unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

case "$VERSION" in
  "" | *[!0-9A-Za-z._-]*)
    echo "release_build: --version is required (letters, digits, dot, underscore, dash)" >&2
    exit 2
    ;;
esac

COMMIT=${COMMIT:-$(git rev-parse HEAD)}
DIRTY=no
if [ -n "$(git status --porcelain)" ]; then
  if [ "$ALLOW_DIRTY" != yes ]; then
    echo "release_build: the working tree is dirty; commit first or pass --allow-dirty" >&2
    exit 2
  fi
  DIRTY=yes
fi

PREFIX=${REGISTRY:+$REGISTRY/}domain-management
API_TAG="$PREFIX-api:$VERSION"
WEB_TAG="$PREFIX-web:$VERSION"
CREATED=$(date -u +%Y-%m-%dT%H:%M:%SZ)

echo "release_build: api image $API_TAG"
set -- --build-arg "PIP_INDEX_URL=${PIP_INDEX_URL:-}" --build-arg "PIP_TRUSTED_HOST=${PIP_TRUSTED_HOST:-}"
if [ -n "${PYTHON_IMAGE:-}" ]; then
  set -- "$@" --build-arg "PYTHON_IMAGE=$PYTHON_IMAGE"
fi
docker build "$@" \
  -f backend/Dockerfile \
  -t "$API_TAG" \
  --label "org.opencontainers.image.title=domain-management-api" \
  --label "org.opencontainers.image.version=$VERSION" \
  --label "org.opencontainers.image.revision=$COMMIT" \
  --label "org.opencontainers.image.created=$CREATED" \
  .

echo "release_build: web image $WEB_TAG"
set -- --build-arg "NPM_REGISTRY=${NPM_REGISTRY:-}" --build-arg "NGINX_CONF=deploy/nginx.prod.conf"
if [ -n "${NODE_IMAGE:-}" ]; then
  set -- "$@" --build-arg "NODE_IMAGE=$NODE_IMAGE"
fi
if [ -n "${NGINX_IMAGE:-}" ]; then
  set -- "$@" --build-arg "NGINX_IMAGE=$NGINX_IMAGE"
fi
docker build "$@" \
  -f frontend/Dockerfile \
  -t "$WEB_TAG" \
  --label "org.opencontainers.image.title=domain-management-web" \
  --label "org.opencontainers.image.version=$VERSION" \
  --label "org.opencontainers.image.revision=$COMMIT" \
  --label "org.opencontainers.image.created=$CREATED" \
  .

API_DIGEST=""
WEB_DIGEST=""
if [ "$PUSH" = yes ]; then
  echo "release_build: publishing images"
  docker push "$API_TAG"
  docker push "$WEB_TAG"
  API_DIGEST=$(docker image inspect --format '{{index .RepoDigests 0}}' "$API_TAG")
  WEB_DIGEST=$(docker image inspect --format '{{index .RepoDigests 0}}' "$WEB_TAG")
fi

# Image ids are needed by the manifest and by the package provenance file alike.
API_ID=$(docker image inspect --format '{{.Id}}' "$API_TAG")
WEB_ID=$(docker image inspect --format '{{.Id}}' "$WEB_TAG")

if [ -n "$SAVE_DIR" ]; then
  mkdir -p "$SAVE_DIR"
  echo "release_build: saving image archives for air-gapped transfer"
  API_ARCHIVE="domain-management-api-$VERSION.tar"
  WEB_ARCHIVE="domain-management-web-$VERSION.tar"
  docker save -o "$SAVE_DIR/$API_ARCHIVE" "$API_TAG"
  docker save -o "$SAVE_DIR/$WEB_ARCHIVE" "$WEB_TAG"
  # A hand-carried package has to be verifiable and self-describing when it arrives, so it carries
  # its own checksums and provenance instead of relying on the sender to pass them along.
  (cd "$SAVE_DIR" && sha256sum "$API_ARCHIVE" "$WEB_ARCHIVE" >SHA256SUMS)
  cat >"$SAVE_DIR/RELEASE.txt" <<EOF
domain-management $VERSION ($([ "$DIRTY" = yes ] && echo "dirty tree" || echo "clean tree"))

commit:  $COMMIT
created: $CREATED
api:     $API_TAG
         $API_ID
web:     $WEB_TAG
         $WEB_ID

Load and pin on the target host:
  docker load -i $API_ARCHIVE
  docker load -i $WEB_ARCHIVE
  set API_IMAGE / WEB_IMAGE to the tags above in the deployment env, with
  RELEASE_VERSION=$VERSION and RELEASE_COMMIT=$COMMIT
  docker compose -f deploy/compose.prod.yaml --env-file <env> up -d --wait

Verify the archives before loading them:  sha256sum -c SHA256SUMS
When a company registry is available, publish with --registry ... --push and pin the resulting
digests instead; this package is for deployments that have none.
EOF
fi

mkdir -p dist
DIST_FILE="dist/release-$VERSION.json"
RELEASE_VERSION=$VERSION RELEASE_COMMIT=$COMMIT RELEASE_DIRTY=$DIRTY RELEASE_CREATED=$CREATED \
  API_TAG=$API_TAG API_ID=$API_ID API_DIGEST=$API_DIGEST \
  WEB_TAG=$WEB_TAG WEB_ID=$WEB_ID WEB_DIGEST=$WEB_DIGEST \
  PYTHON_IMAGE=${PYTHON_IMAGE:-} NODE_IMAGE=${NODE_IMAGE:-} NGINX_IMAGE=${NGINX_IMAGE:-} \
  PIP_INDEX_URL=${PIP_INDEX_URL:-} NPM_REGISTRY=${NPM_REGISTRY:-} \
  DIST_FILE=$DIST_FILE python3 - <<'PY'
import json
import os
from pathlib import Path

manifest = {
    "version": os.environ["RELEASE_VERSION"],
    "commit": os.environ["RELEASE_COMMIT"],
    "dirty": os.environ["RELEASE_DIRTY"] == "yes",
    "created_at": os.environ["RELEASE_CREATED"],
    "images": {
        "api": {
            "tag": os.environ["API_TAG"],
            "id": os.environ["API_ID"],
            "digest": os.environ["API_DIGEST"],
        },
        "web": {
            "tag": os.environ["WEB_TAG"],
            "id": os.environ["WEB_ID"],
            "digest": os.environ["WEB_DIGEST"],
        },
    },
    # Non-secret build inputs, recorded so a rebuild is reproducible on the same sources.
    "sources": {
        "python_image": os.environ["PYTHON_IMAGE"],
        "node_image": os.environ["NODE_IMAGE"],
        "nginx_image": os.environ["NGINX_IMAGE"],
        "pip_index_url": os.environ["PIP_INDEX_URL"],
        "npm_registry": os.environ["NPM_REGISTRY"],
    },
}
path = Path(os.environ["DIST_FILE"])
temporary = path.with_name(path.name + ".tmp")
temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
os.replace(temporary, path)
PY

cat <<EOF
release_build: done
  version:  $VERSION
  commit:   $COMMIT$([ "$DIRTY" = yes ] && echo " (dirty tree)")
  api:      $API_TAG
  web:      $WEB_TAG
$([ -n "$API_DIGEST" ] && echo "  api digest: $API_DIGEST")
$([ -n "$WEB_DIGEST" ] && echo "  web digest: $WEB_DIGEST")
  manifest: $DIST_FILE
Pin API_IMAGE / WEB_IMAGE in the deployment env file to the digests above before deploying.
EOF
