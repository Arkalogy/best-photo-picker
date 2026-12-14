#!/usr/bin/env bash
# Scan the staged changes for secrets with gitleaks (rules in .gitleaks.toml).
# Both commit hooks call this: .pre-commit-config.yaml and .githooks/pre-commit.
#
# Without gitleaks it prints a note and passes: bpp is public, and a
# contributor is not stopped by a tool they were never asked to install.
# Exits non-zero only when gitleaks reports a leak (or fails to run).

set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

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
