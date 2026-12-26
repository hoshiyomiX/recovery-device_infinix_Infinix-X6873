#!/usr/bin/env bash
set -euo pipefail
bin=$(mktemp -d "$RUNNER_TEMP/fox-lint.XXXXXXXX")
pins=$PWD/tools/ci/tools.sha256
(
    cd "$bin"
    curl -fsSLO --max-time 60 --retry 1 https://github.com/rhysd/actionlint/releases/download/v1.7.12/actionlint_1.7.12_linux_amd64.tar.gz
    curl -fsSLO --max-time 60 --retry 1 https://github.com/koalaman/shellcheck/releases/download/v0.12.0/shellcheck-v0.12.0.linux.x86_64.tar.xz
    grep '  .*tar\.' "$pins" | sha256sum -c -
    tar -xzf actionlint_1.7.12_linux_amd64.tar.gz actionlint
    tar -xJf shellcheck-v0.12.0.linux.x86_64.tar.xz --strip-components=1 shellcheck-v0.12.0/shellcheck
)
export PATH="$bin:$PATH"
actionlint .github/workflows/*.yml
for script in tools/ci/*.sh tools/build-fox.sh tools/fox-lunch.sh; do
    bash -n "$script"
    shellcheck -x "$script"
done
