#!/usr/bin/env bash
set -euo pipefail
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
prefix=""
project_root=""
external_qe=""
runtime_repair=0
usage() {
    echo "usage: $0 --prefix DIR --project-root DIR [--source DIR | --external-qe DIR] [--jobs N] [--repair]"
}
while (($#)); do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --prefix|--project-root|--jobs|--source|--external-qe)
            [[ $# -ge 2 && -n "$2" ]] || { echo "Missing value for $1" >&2; exit 2; }
            case "$1" in
                --prefix) prefix="$2" ;;
                --project-root) project_root="$2" ;;
                --source|--external-qe) external_qe="$2" ;;
            esac
            shift 2 ;;
        --repair) runtime_repair=1; shift ;;
        *) echo "Unsupported argument: $1" >&2; exit 2 ;;
    esac
done
[[ -n "$prefix" && -n "$project_root" ]] || { usage >&2; exit 2; }
project_root="$(cd "$project_root" && pwd)"
source "$project_root/skills/quantum-espresso/scripts/prerequisites.sh"
qe_platform
qe_python
if [[ -n "$external_qe" ]]; then
    "$bootstrap_python" "$project_root/skills/quantum-espresso/scripts/finalize_runtime.py" --check-disk --external-qe "$external_qe" "$prefix"
    ext_args=(--external-qe "$external_qe")
    if [[ "$runtime_repair" == "1" ]]; then
        ext_args+=(--repair)
    fi
    "$bootstrap_python" "$project_root/skills/quantum-espresso/scripts/finalize_runtime.py" "${ext_args[@]}" "$prefix"
    exit 0
fi
"$bootstrap_python" "$project_root/skills/quantum-espresso/scripts/finalize_runtime.py" --check-disk "$prefix"
runtime_profile="quantum-espresso"
source "$project_root/scripts/runtime_environment.sh"
"$python" "$project_root/skills/quantum-espresso/scripts/finalize_runtime.py" "$prefix"
