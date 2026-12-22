#!/usr/bin/env bash
# Print the CHANGELOG.md section of one version, without its heading; fail when there is none.
# Usage: scripts/release_notes.sh VERSION
set -euo pipefail
version=${1:?usage: scripts/release_notes.sh VERSION}
cd "$(dirname "$0")/.."
notes=$(awk -v head="## $version " '/^## /{on = index($0 " ", head) == 1; next} on' CHANGELOG.md)
[ -n "${notes//[[:space:]]/}" ] || { echo "CHANGELOG.md has no section for $version" >&2; exit 1; }
printf '%s\n' "$notes"
