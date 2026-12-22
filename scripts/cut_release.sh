#!/usr/bin/env bash
# Check that HEAD is ready to be released as VERSION, then print the tag and push commands,
# or run them with --push. The tag starts .github/workflows/publish.yml: tests, build, PyPI,
# GitHub Release.
# Usage: scripts/cut_release.sh VERSION [--push]
set -euo pipefail
usage="usage: scripts/cut_release.sh VERSION [--push]"
version=${1:?$usage}
mode=${2:-}
case "$mode" in ""|--push) ;; *) echo "$usage" >&2; exit 2;; esac
cd "$(dirname "$0")/.."
fail() { echo "cut_release: $*" >&2; exit 1; }

[ -z "$(git status --porcelain)" ] || fail "the working tree is not clean"
declared=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml | head -1)
[ "$declared" = "$version" ] || fail "pyproject.toml says $declared, not $version"
case "$version" in *dev*) fail "$version is a development version";; esac
scripts/release_notes.sh "$version" > /dev/null
tag="v$version"
! git rev-parse -q --verify "refs/tags/$tag" > /dev/null || fail "tag $tag already exists here"
remote_tag=$(git ls-remote --tags origin "refs/tags/$tag") || fail "cannot read the tags of origin"
[ -z "$remote_tag" ] || fail "tag $tag already exists on origin"

echo "$(git rev-parse --short HEAD) is ready to be released as $version"
if [ "$mode" = --push ]; then
  git tag -a "$tag" -m "$version"
  git push --atomic origin HEAD:main "$tag"
else
  echo "Next (or run this again with --push):"
  echo "  git tag -a $tag -m $version"
  echo "  git push --atomic origin HEAD:main $tag"
fi
