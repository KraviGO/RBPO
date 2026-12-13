#!/usr/bin/env bash
set -euo pipefail

syft_image=ghcr.io/anchore/syft:v1.57.2@sha256:e97e20b6e6d1699c60296b66ab337941724f9bd06ac279d893eda89601fc4b2a
trivy_image=ghcr.io/aquasecurity/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36

cd "$(dirname "${BASH_SOURCE[0]}")/.."
report_dir=${1:-reports/s11}
cache_dir=${S11_TRIVY_CACHE_DIR:-reports/s11-cache}
mkdir -p "$report_dir" "$cache_dir"
report_dir=$(cd "$report_dir" && pwd -P)
cache_dir=$(cd "$cache_dir" && pwd -P)
scratch_dir=$(mktemp -d)
trap 'rm -rf -- "$scratch_dir"' EXIT
mkdir "$scratch_dir/temp"

checked_commit=$(git rev-parse HEAD)
if [[ -n ${GITHUB_SHA:-} && $checked_commit != "$GITHUB_SHA" ]]; then
    printf '%s\n' "Unexpected checkout SHA: $checked_commit" >&2
    exit 1
fi

printf '%s\n' "$checked_commit" > "$report_dir/checked_commit.txt"
git status --porcelain=v1 --untracked-files=all > "$report_dir/worktree-status.txt"
printf '%s\n' "$syft_image" "$trivy_image" > "$report_dir/tool-images.txt"
printf '%s\n' 'API and worker images, including installed Debian and Python packages.' \
    'Syft: CycloneDX component inventories. Trivy sbom: installed application libraries.' \
    'Trivy image: installed OS and application libraries, vulnerability scanner only.' > "$report_dir/scope.txt"
git ls-files -c -o --exclude-standard -z -- \
    .dockerignore Dockerfile worker/Dockerfile pyproject.toml alembic.ini app worker payment_stub migrations \
    | python3 -c '
from hashlib import sha256
from pathlib import Path
import os
import sys
for name in sorted(set(sys.stdin.buffer.read().split(b"\0")) - {b""}):
    path = Path(os.fsdecode(name))
    if path.is_file():
        print(f"{sha256(path.read_bytes()).hexdigest()}  {path}")
' > "$report_dir/build-inputs.sha256"
context_id=$(python3 -c 'from hashlib import sha256; import sys; print(sha256(sys.stdin.buffer.read()).hexdigest())' \
    < "$report_dir/build-inputs.sha256")

container_user="$(id -u):$(id -g)"
input_mount="type=bind,src=$scratch_dir,dst=/inputs,readonly"
scratch_mount="type=bind,src=$scratch_dir/temp,dst=/tmp"
report_mount="type=bind,src=$report_dir,dst=/reports,readonly"
cache_mount="type=bind,src=$cache_dir,dst=/cache"

docker run --rm --network none --user "$container_user" "$syft_image" version > "$report_dir/syft-version.txt"
if [[ ${S11_REUSE_TRIVY_DB:-0} != 1 ]]; then
    docker run --rm --user "$container_user" --mount "$cache_mount" \
        --env TRIVY_SKIP_VERSION_CHECK=true "$trivy_image" image --cache-dir /cache --download-db-only
fi
docker run --rm --network none --user "$container_user" --mount "$cache_mount" \
    --env TRIVY_SKIP_VERSION_CHECK=true "$trivy_image" --cache-dir /cache version --format json > "$report_dir/trivy-version.json"

trivy_scan() {
    docker run --rm --network none --user "$container_user" \
        --mount "$input_mount" --mount "$scratch_mount" --mount "$report_mount" --mount "$cache_mount" \
        --env TRIVY_SKIP_VERSION_CHECK=true "$trivy_image" "$@" \
        --cache-dir /cache --skip-db-update --offline-scan --scanners vuln --format json --exit-code 0
}

printf 'role\timage_id\tplatform\timage_tag\n' > "$report_dir/image-ids.tsv"
printf 'role\tconfig_digest\n' > "$report_dir/image-config-digests.tsv"

scan_image() {
    local role=$1 dockerfile=$2 image metadata
    image="transcribai-$role:s11-${context_id:0:16}"
    docker build --file "$dockerfile" --tag "$image" \
        --label "org.opencontainers.image.revision=$checked_commit" \
        --label "org.transcribai.s11.build-inputs-sha256=$context_id" .
    metadata=$(docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$image")
    printf '%s\t%s\t%s\t%s\n' "$role" "${metadata% *}" "${metadata#* }" "$image" >> "$report_dir/image-ids.tsv"

    docker image save --output "$scratch_dir/image.tar" "$image"
    SYFT_CHECK_FOR_APP_UPDATE=false docker run --rm --network none --user "$container_user" \
        --env SYFT_CHECK_FOR_APP_UPDATE --env XDG_CACHE_HOME=/tmp/syft-cache \
        --mount "$input_mount" --mount "$scratch_mount" "$syft_image" \
        scan docker-archive:/inputs/image.tar --output cyclonedx-json > "$report_dir/$role.sbom.cdx.json"
    trivy_scan sbom --pkg-types library "/reports/$role.sbom.cdx.json" > "$report_dir/$role.sca.json"
    trivy_scan image --pkg-types os,library --input /inputs/image.tar > "$report_dir/$role.image.json"
    python3 -c '
import json
import sys
role, checked_commit, context_id = sys.argv[1:]
metadata = json.load(sys.stdin)["Metadata"]
labels = metadata["ImageConfig"]["config"]["Labels"]
if (labels["org.opencontainers.image.revision"], labels["org.transcribai.s11.build-inputs-sha256"]) != (checked_commit, context_id):
    raise SystemExit(f"{role}: scanned image labels differ from the build inputs")
digest = metadata["ImageID"]
print(f"{role}\t{digest}")
' "$role" "$checked_commit" "$context_id" < "$report_dir/$role.image.json" >> "$report_dir/image-config-digests.tsv"
    rm -- "$scratch_dir/image.tar"
}

scan_image api Dockerfile
scan_image worker worker/Dockerfile
