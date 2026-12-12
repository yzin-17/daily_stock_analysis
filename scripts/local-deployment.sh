#!/usr/bin/env bash
# 本地部署准备接口；不创建、重启或删除容器。
set -Eeuo pipefail
app_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mode="${1:-}"
shift || true
case "$mode" in
  storage-acceptance-program) [[ $# == 0 ]] || exit 2; cat "$app_dir/scripts/local-runtime/verify-storage-live.py" ;;
  storage-cutover-command)
    [[ $# == 1 && ( "$1" = apply || "$1" = rollback ) ]] || exit 2
    printf '%s\n' python -B scripts/local-runtime/storage-cutover.py "$1"
    ;;
  postgres-schema) [[ $# == 0 ]] || exit 2; cat "$app_dir/src/data/minute_postgres.sql" ;;
  sync-preflight) bash "$app_dir/scripts/deployment/preflight.sh" "$@" ;;
  sync-payload)
    [[ $# == 1 && "$1" = /* ]] || exit 2
    node "$app_dir/scripts/deployment/dsa-code-payload.mjs" build "$app_dir" "$@"
    ;;
  build-config)
    [[ $# == 1 && "$1" = /* ]] || exit 2
    node -e 'console.log(JSON.stringify({services:{dsa:{build:{additional_contexts:{longbridge_upstream:process.argv[1]+"/sdk-source"}}}}}))' "$1"
    ;;
  prepare-build)
    [[ $# == 2 && "$1" = /* && "$2" = /* ]] || exit 2
    bash "$app_dir/scripts/prepare-local-sdk-source.sh" "$1" "${LONG_BRIDGE_SOURCE_CACHE:-$2}"
    ;;
  cleanup-build)
    [[ $# == 1 && "$1" = /* ]] || exit 2
    rm -rf -- "$1/sdk-source" "$1/sdk-source-output"
    ;;
  snapshot-state|archive-state)
    [[ $# == 0 ]] || exit 2
    node "$app_dir/scripts/deployment/export-state.mjs" "$mode"
    ;;
  stage-named-v1-state) python3 "$app_dir/scripts/local-runtime/preview_named_v1_policy.py" "$@" ;;
  snapshot-state-program) [[ $# == 0 ]] || exit 2; cat "$app_dir/scripts/deployment/snapshot-state.py" ;;
  state-tree-program) [[ $# == 0 ]] || exit 2; cat "$app_dir/scripts/deployment/state-tree-digest.py" ;;
  *) printf '用法：local-deployment.sh <postgres-schema|sync-preflight|sync-payload|build-config|prepare-build|cleanup-build|snapshot-state|archive-state|stage-named-v1-state|snapshot-state-program|state-tree-program> <参数>\n' >&2; exit 2 ;;
esac
