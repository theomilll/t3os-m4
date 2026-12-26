#!/usr/bin/env bash
set -euo pipefail
fail() { printf 'Guest Chrome: %s\n' "$*" >&2; exit 1; }
[[ $(uname -sm) == "Linux aarch64" && $(id -un) == tester && $HOME == /home/tester ]] ||
  fail "use the ARM64 tester guest"
systemd-detect-virt --vm --quiet || fail "expected a disposable VM"
. /etc/os-release
[[ $ID:$VERSION_ID == ubuntu:26.04 && $(dpkg --print-architecture) == arm64 ]] ||
  fail "expected Ubuntu 26.04 arm64"
source "$(dirname "$0")/chrome-package.sh"
base=$HOME/.local/share/t3os-guest
[[ -x $base/current/bin/t3os-guest && $(realpath "$base") == "$base" ]] || fail "run dev/guest setup first"
read -r version bytes digest < <(python3 -IB "$(dirname "$0")/chrome_pin.py") || fail "invalid Chrome pin"
url="https://dl.google.com/linux/chrome/deb/pool/main/g/google-chrome-stable/google-chrome-stable_${version}_arm64.deb"
chrome=/opt/google/chrome
[[ ! -L /opt/google && ! -L $chrome ]] || fail "refusing redirected browser directory"
export LC_ALL=C
umask 077
source_dir=$(dirname "$0")/playwright
lock=$(sha256sum "$source_dir/package-lock.json" | cut -d' ' -f1)
target="$base/playwright-$lock"
playwright_paths "$base" "$target" || fail "unexpected Playwright path"
verify() {
  [[ $(chrome_digest "$chrome" 0) == "$digest" ]] || fail "Chrome pin differs. Run dev/guest chrome"
  [[ $("$chrome/chrome" --version) == *"${version%-*}"* ]] || fail "unexpected Chrome version"
  readelf -h "$chrome/chrome" | grep -F 'Machine:' | grep -F 'AArch64'
  playwright_matches "$base" "$target" "$source_dir/package-lock.json" || fail "Playwright pin differs. Run dev/guest chrome"
  expected=$(jq -er '.dependencies["@playwright/test"]' "$source_dir/package.json")
  [[ $("$base/node_modules/.bin/playwright" --version) == "Version $expected" ]] || fail "unexpected Playwright version"
  "$chrome/chrome" --version
  echo "Playwright $expected"
}
if [[ ${1-} == --verify ]]; then
  verify
  exit 0
fi
[[ $(df -B1 --output=avail / | tail -1) -gt 6442450944 ]] || fail "need 6 GiB free"
old=""
if [[ -e $chrome ]]; then
  old=$(chrome_digest "$chrome" 0) || fail "existing Chrome is not a managed installation"
fi
temp=$(mktemp -d "$base/.chrome-XXXXXXXX")
trap 'rm -rf "$temp"' EXIT
if [[ ! -d $target ]]; then
  cp -R "$source_dir" "$temp/app"
  npm ci --prefix "$temp/app" --cache "$temp/npm-cache" --ignore-scripts --no-fund --no-audit
  mv -T "$temp/app" "$target"
fi
cmp "$source_dir/package-lock.json" "$target/package-lock.json"
test -x "$target/node_modules/.bin/playwright"
if [[ $old != "$digest" ]]; then
  archive=${1:-$temp/chrome.deb}
  if [[ $# == 0 ]]; then
    curl --proto '=https' --proto-redir '=https' -fsSL --max-time 240 --max-filesize "$bytes" -o "$archive" "$url"
  fi
  check_archive "$archive" "$bytes" "$digest" || fail "unexpected Chrome package size or checksum"
  sudo -n /bin/bash -euo pipefail -c "$(declare -f chrome_digest activate_chrome)"'

    check_version() {
      output=$(timeout 15 /usr/sbin/runuser -u tester -- "$1" --version) && [[ $output == *"${2%-*}"* ]]
    }
    test ! -L /opt/google
    test ! -L /opt/google/chrome
    test "$(stat -c %u /opt)" = 0
    mkdir -p /opt/google
    test "$(stat -c %u /opt/google)" = 0
    if [[ -n $3 ]]; then
      test ! -e "/opt/google/.t3os-previous-$3"
      test ! -L "/opt/google/.t3os-previous-$3"
    fi
    umask 022
    stage=$(mktemp -d /opt/.t3os-chrome-XXXXXXXX)
    prior=$3
    cleanup() {
      if [[ -n $prior && -e $stage/opt/google/chrome/.t3os-sha256 && $(<"$stage/opt/google/chrome/.t3os-sha256") == "$prior" ]]; then
        echo "Retaining previous Chrome at $stage" >&2
      else
        rm -rf -- "$stage"
      fi
    }
    trap cleanup EXIT
    cat >"$stage/chrome.deb"
    printf "%s  %s\n" "$1" "$stage/chrome.deb" | sha256sum --check --status
    test "$(dpkg-deb -f "$stage/chrome.deb" Architecture)" = arm64
    test "$(dpkg-deb -f "$stage/chrome.deb" Version)" = "$2"
    dpkg-deb --fsys-tarfile "$stage/chrome.deb" |
      tar -x -C "$stage" --no-same-owner --no-same-permissions \
        --exclude=chrome-sandbox --exclude=cron --exclude=apparmor.d --exclude=chrome-management-service \
        ./opt/google/chrome
    test -x "$stage/opt/google/chrome/chrome"
    test -z "$(find "$stage/opt/google/chrome" \( -type l -o -perm /6000 \) -print -quit)"
    echo "$1" >"$stage/opt/google/chrome/.t3os-sha256"
    activate_chrome "$stage/opt/google/chrome" /opt/google "$3" "$2"
  ' bash "$digest" "$version" "$old" < "$archive"
fi
ln -s "$target/node_modules" "$temp/modules"
mv -Tf "$temp/modules" "$base/node_modules"
verify
