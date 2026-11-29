#!/usr/bin/env bash
set -euo pipefail
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo"
export S20P_AUTOBUILD=1
export S20P_CI_DIR="$repo/ci"
export S20P_CAPTURE_DIR="$repo/output"
export S20P_UPSTREAM_COMMIT="${S20P_UPSTREAM_COMMIT:-}"
export S20P_HTTP_LOG="$S20P_CAPTURE_DIR/provenance/http-inputs.jsonl"
export S20P_BUILD_LOG="$S20P_CAPTURE_DIR/logs/build.log"
export S20P_MOBILE_PACKAGES_FILE="$repo/ci/mobile-usb-packages.txt"
unset ADD_CONFIG_FRAGMENTS REMOVE_CONFIG_FRAGMENTS
[[ ! -e action_build && ! -e output/reports/build-status.json && ! -e output/logs/build.log ]] || {
    echo 'Use a fresh checkout/output for each build; previous evidence will not be overwritten.' >&2
    exit 1
}
for required in ci/verify-build-revision.sh ci/collect-evidence.py "$S20P_MOBILE_PACKAGES_FILE"; do
    [[ -f $required ]] || { echo "Required build input missing: $required" >&2; exit 1; }
done
[[ $S20P_UPSTREAM_COMMIT =~ ^[0-9a-f]{40}$ ]] || {
    echo 'Automated S20P builds require one verified exact upstream commit SHA.' >&2
    exit 1
}
mkdir -p "$S20P_CAPTURE_DIR/logs" "$S20P_CAPTURE_DIR/provenance" "$S20P_CAPTURE_DIR/reports"
TZ=Asia/Shanghai date +%Y%m%d > "$S20P_CAPTURE_DIR/provenance/build-date.txt"
unset UPSTREAM_BASE UPSTREAM_REV BASE_REV REBOOT GET_REV REVISION
set +e
(
    set -euo pipefail
    bash ./wrt_core/pre_clone_action.sh S20P-WIFI-YES
    bash ci/verify-build-revision.sh "$repo/action_build"
    bash ./build.sh S20P-WIFI-YES ''
) 2>&1 | tee "$S20P_BUILD_LOG"
pipeline_status=("${PIPESTATUS[@]}")
build_status=${pipeline_status[0]}
log_status=${pipeline_status[1]}
set -e
printf '{"build_exit":%d,"log_exit":%d}\n' "$build_status" "$log_status" > output/reports/build-status.json
if (( build_status != 0 || log_status != 0 )); then
    if (( build_status != 0 )); then exit "$build_status"; fi
    exit "$log_status"
fi
mkdir -p output/release
archive_name="s20p-samebuild-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}.tar.gz"
tar -C output --exclude='./release' --exclude='./inspection/rootfs' --exclude='./.fakeroot.state' \
    -czf "output/release/$archive_name" .
(cd output/release && sha256sum "$archive_name" > SHA256SUMS)
if [[ -n ${GITHUB_OUTPUT:-} ]]; then
    echo 'publish_candidate=true' >> "$GITHUB_OUTPUT"
    echo "archive=$archive_name" >> "$GITHUB_OUTPUT"
fi
