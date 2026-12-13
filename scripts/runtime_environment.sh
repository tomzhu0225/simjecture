# Sourced by solver installers after argument validation.
# The application Python performs downloads; compiler/runtime packages remain local.
bootstrap_python="${SIMJECTURE_BOOTSTRAP_PYTHON:-python3}"
prepare_args=("$runtime_profile" "$prefix")
if [[ "${runtime_repair:-0}" == "1" ]]; then
    prepare_args+=(--repair)
fi
"$bootstrap_python" "$project_root/scripts/prepare_runtime.py" "${prepare_args[@]}"
export CONDA_PREFIX="$prefix"
export PATH="$prefix/bin:$PATH"
# Conda compiler activation selects the matching sysroot and link libraries.
set +u
for activation in "$prefix"/etc/conda/activate.d/*.sh; do
    [[ ! -f "$activation" ]] || source "$activation"
done
set -u
python="$prefix/bin/python"
