#!/usr/bin/env bash

chrome_digest() {
  local dir=$1 marker=$1/.t3os-sha256 owner=$2 digest
  [[ ! -L $dir && ! -L $marker && ! -L $dir/chrome && -d $dir && -f $marker && -x $dir/chrome ]] || return 1
  [[ $(stat -c %u "$dir" "$marker" "$dir/chrome" | sort -u) == "$owner" ]] || return 1
  digest=$(<"$marker")
  [[ $digest =~ ^[a-f0-9]{64}$ ]] || return 1
  printf '%s\n' "$digest"
}

check_archive() {
  [[ -f $1 && $(stat -c %s "$1") == "$2" && $(sha256sum <"$1" | cut -d' ' -f1) == "$3" ]]
}

playwright_paths() {
  local base=$1 target=$2 link=$1/node_modules
  [[ ! -L $target && ( ! -e $target || -d $target ) ]] || return 1
  [[ ! -L $target/node_modules && ! -L $target/package-lock.json ]] || return 1
  if [[ -L $link ]]; then
    [[ $(readlink "$link") =~ ^"$base"/playwright-[0-9a-f]{64}/node_modules$ ]]
  else
    [[ ! -e $link ]]
  fi
}

playwright_matches() {
  local base=$1 target=$2 lock=$3
  playwright_paths "$base" "$target" &&
    [[ $(readlink "$base/node_modules") == "$target/node_modules" ]] &&
    [[ -x $target/node_modules/.bin/playwright ]] &&
    [[ $(realpath "$target/node_modules/.bin/playwright") == "$target"/node_modules/* ]] &&
    cmp -s "$lock" "$target/package-lock.json"
}

activate_chrome() {
  local next=$1 dir=$2 old=$3 version=$4
  local live=$dir/chrome
  if [[ -n $old ]]; then
    [[ $(chrome_digest "$live" "$EUID") == "$old" ]] || return 1
    mv --exchange --no-copy -T "$next" "$live"
  else
    [[ ! -e $live && ! -L $live ]] || return 1
    mv -T "$next" "$live"
  fi
  if ! check_version "$live/chrome" "$version"; then
    if [[ -n $old ]]; then
      mv --exchange --no-copy -T "$next" "$live"
    else
      mv -T "$live" "$next"
    fi
    return 1
  fi
  if [[ -n $old ]]; then
    mv -T "$next" "$dir/.t3os-previous-$old"
  fi
}
