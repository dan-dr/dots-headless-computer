#!/bin/sh
# Credential-free repository checks. No system installation or network needed.
set -eu
cd -P -- "$(dirname -- "$0")/.."
for script in setup.sh connect.sh deploy.sh scripts/check.sh examples/unkernel/*.sh tests/linux/*.sh; do
    sh -n "$script"
done
bash -n scripts/committer
python3 -ISB -m unittest discover -s tests
python3 -ISB scripts/check_docs.py
if command -v node >/dev/null; then
    node --check examples/unkernel/tab.mjs
else
    echo "SKIP  Install Node to syntax-check the optional browser example."
fi
if command -v shellcheck >/dev/null; then
    shellcheck setup.sh connect.sh deploy.sh scripts/check.sh scripts/committer examples/unkernel/*.sh tests/linux/*.sh
fi
if [ "${CHECK_RUFF:-0}" = 1 ]; then
    ruff check --isolated --no-cache --select E4,E7,E9,F,B --target-version py39 scripts tests examples
    ruff format --isolated --no-cache --check --line-length 110 --target-version py39 scripts tests examples
fi
if command -v git >/dev/null && [ -d .git ]; then
    git diff --check
fi
echo "PASS  Project checks."
