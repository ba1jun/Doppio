#!/usr/bin/env bash
# Provision an isolated release checkout without starting a guest or deploying websites.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
project="$PWD"
cache="$PWD/var/osworld"
release="osworld-v2.1"
root="$cache/OSWorld-V2"
web="$cache/OSWorld-web"
case "${1:-}" in
    ""|--sources-only|--check-access|--guest|--runtime) ;;
    *) echo "Usage: $0 [--sources-only|--check-access|--guest|--runtime]" >&2; exit 2 ;;
esac
if [[ -x "$root/.venv/bin/python" && "${1:-}" == "--check-access" ]]; then
    exec "$root/.venv/bin/python" "$project/benchmark/osworld_download.py" --check-access
fi
mkdir -p "$cache"
checkout() {
    local repo="$1" target="$2" revision="$3"
    if [[ ! -d "$target" ]]; then
        git clone --branch "$release" --depth 1 "https://github.com/$repo.git" "$target"
    fi
    if [[ "$(git -C "$target" rev-parse HEAD)" != "$revision" ]] ||
        ! git -C "$target" diff --quiet HEAD -- . ':(exclude)evaluation_examples/settings/proxy/dataimpulse.json'; then
        echo "Unexpected or modified $target. Preserving it." >&2
        exit 2
    fi
}
checkout xlang-ai/OSWorld-V2 "$root" 3d778a3c9a34a079316f70df023b166700445792
checkout Task-Web/OSWorld-web "$web" 60c89fe6a8ed934668619d8d26132848239eb8ee
git -C "$root" submodule update --init --depth 1 desktop_env/server
git -C "$web" -c url.https://github.com/Task-Web/.insteadOf=git@github.com:Task-Web/ \
    submodule update --init --depth 1 --jobs 4
cd "$root"
uv sync --frozen --python 3.12
# Public release metadata only. The evaluation runner verifies this inventory before use.
if [[ ! -e "$cache/gated-inventory.json" ]]; then
    curl --proto '=https' --fail --silent --show-error --location --retry 3 \
        --output "$cache/gated-inventory.json.part" \
        'https://huggingface.co/api/datasets/xlangai/osworld_v2_assets_gated/revision/384b3834faba5700a7b589e6cc181490c9808949?blobs=true'
    mv "$cache/gated-inventory.json.part" "$cache/gated-inventory.json"
fi
if [[ "${1:-}" == "--sources-only" ]]; then
    echo "Installed $release sources and runner only. Gated tasks and assets excluded."
    exit 0
fi
if [[ "${1:-}" == "--guest" ]]; then
    exec .venv/bin/python "$project/benchmark/osworld_guest.py"
fi
if [[ "${1:-}" == "--runtime" ]]; then
    exec .venv/bin/python "$project/benchmark/osworld_runtime.py"
fi
# Probe both gates, recover transient failures, and verify pinned downloads independently.
.venv/bin/python "$project/benchmark/osworld_download.py" "$@"
if [[ "${1:-}" == "--check-access" ]]; then exit 0; fi
echo "Run make osworld-check in Doppio. Configure the website environment before online tasks."
