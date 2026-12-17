#!/usr/bin/env bash
# Scan the staged changes for secrets with gitleaks (rules in .gitleaks.toml).
# Both commit hooks call this: .pre-commit-config.yaml and .githooks/pre-commit.
#
# Without gitleaks it prints a note and passes: bpp is public, and a
# contributor is not stopped by a tool they were never asked to install.
# Exits non-zero only when gitleaks reports a leak (or fails to run).
#
# With `--range A..B` it scans those commits instead; CI does that for a
# pull request, and there a missing gitleaks is a failure.

set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

if [ "${1:-}" = "--range" ]; then
  range="${2:?usage: secret-scan.sh --range A..B}"
  # An unknown commit must not pass as "nothing to scan".
  count=$(git rev-list --count "$range" --)
  echo "Scanning $count commit(s) for secrets"
  exec gitleaks git --log-opts="$range" --config=.gitleaks.toml --redact --no-banner
fi

if ! command -v gitleaks >/dev/null 2>&1; then
  echo "note: gitleaks is not installed, so the secret scan was skipped. Install it" >&2
  echo "(brew install gitleaks, or https://github.com/gitleaks/gitleaks#installing)" >&2
  echo "to scan commits locally." >&2
  exit 0
fi

# `gitleaks git` came in 8.19; older releases spell the same scan `protect`.
if gitleaks git --help >/dev/null 2>&1; then
  exec gitleaks git --pre-commit --staged --config=.gitleaks.toml --redact --no-banner
fi
exec gitleaks protect --staged --config=.gitleaks.toml --redact --no-banner
