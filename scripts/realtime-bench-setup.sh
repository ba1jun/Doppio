#!/usr/bin/env bash
# Install the official Linux release locally. No root, host service or model.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
test "$(uname -sm)" = "Linux x86_64"
mkdir -p var/realtime-bench
cd var/realtime-bench
fetch() {
    local name="$1" digest="$2" url="$3"
    if [[ ! -e "$name" ]]; then
        curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 -C - -o "$name.part" "$url"
        echo "$digest  $name.part" | sha256sum --check
        mv "$name.part" "$name"
    fi
    echo "$digest  $name" | sha256sum --check
}
if [[ $# -eq 1 && "$1" == "--local-apptainer" ]]; then
    fetch apptainer.deb 70f19af846501acfbc2e42e7cfeee9ee11ddbbfa1c3502d0d99cde34e8e0af05 \
        https://github.com/apptainer/apptainer/releases/download/v1.4.5/apptainer_1.4.5_amd64.deb
    if [[ ! -d runtime ]]; then
        dpkg-deb -x apptainer.deb runtime
        ln -s ../etc runtime/usr/etc
        ln -s ../var runtime/usr/var
    fi
    export PATH="$PWD/runtime/usr/bin:$PATH"
elif [[ $# -ne 0 ]]; then
    echo "Usage: $0 [--local-apptainer]" >&2
    exit 2
fi
apptainer version | grep -E '^1\.4\.'
fetch env.zip 559171db844c80110105df489e1176589901314a4125a33f60fad1d550161c49 \
    https://github.com/RealtimeAgents/Realtime-Bench/releases/download/env-1.5/env.zip
if [[ ! -d env ]]; then
    unzip -q env.zip
fi
cd env
./setup.sh
(cd .cache/apptainer && sha256sum --check ../../images/SHA256SUMS)
