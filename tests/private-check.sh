#!/usr/bin/env bash
# Fails when a tracked file has data that does not belong in a public repo.
#
#   tests/private-check.sh                           keys, home folders, tailnets, private addresses
#   PRIVATE_TERMS=$'word\nother' tests/private-check.sh    these words too, one regex per line
#
set -euo pipefail
cd "$(dirname "$0")/.."
self=tests/private-check.sh
tree=()
if (( $# )); then
  [[ $# == 1 && $1 =~ ^[0-9a-f]{40}$ ]] || exit 2
  git cat-file -e "$1^{commit}"
  tree=("$1")
  paths=(ls-tree -rz --name-only "$1")
else
  paths=(ls-files -z)
fi
git "${paths[@]}" | while IFS= read -r -d '' path; do
  if [[ /$path/ == */.local/* || $path == *-HANDOFF.md ]]; then
    echo 'private-check: local project state must stay out of Git' >&2
    exit 1
  fi
done
found=0
check() { # check <kind> <git grep flags and pattern...>
  local kind=$1 hits
  shift
  hits=$(git -c grep.threads=2 grep -nI "$@" ${tree[@]+"${tree[@]}"} -- . ":!$self" |
    sed -E 's/^[0-9a-f]{40}://' | cut -d: -f1,2) || [[ $? == 1 ]] || exit 2
  [[ -n $hits ]] || return 0
  sed "s|^|$kind: |" <<<"$hits"
  found=1
}
check 'private key' -E -e '-----BEGIN [A-Z ]*PRIVATE KEY-----'
check 'token' -E -e '(gh[pousr]_[A-Za-z0-9]{30}|github_pat_[A-Za-z0-9_]{30}|sk-[A-Za-z0-9_-]{24}|xox[abp]-[0-9]|AKIA[0-9A-Z]{16}|tskey-[a-z]+-[A-Za-z0-9]{8})'
# octocat, tester and user are the names in examples and tests.
check 'home folder' -P -e '/(home|Users)/(?!(octocat|tester|user|you)\b)[a-z][a-z0-9_-]*'
check 'tailnet name' -P -e '(?<![\w-])(?!(login|your-tailnet|example)\.)[a-z0-9-]+\.ts\.net\b'
check 'private address' -P -e '\b(?!(10\.0\.0\.0/8|172\.16\.0\.0/12|192\.168\.0\.0/16)\b)(10\.\d{1,3}|192\.168|172\.(1[6-9]|2\d|3[01])|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.\d{1,3}\.\d{1,3}\b'
while IFS= read -r term; do
  [[ -z $term ]] || check 'private term' -iP -e "(?<![a-z0-9])($term)(?![a-z0-9])"
done <<<"${PRIVATE_TERMS:-}"
if ((found)); then
  echo "private-check: remove these before the repo is public" >&2
  exit 1
fi
echo "private-check: ok"
