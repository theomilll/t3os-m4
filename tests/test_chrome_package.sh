#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source dev/chrome-package.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
before=$(printf a%.0s {1..64})
after=$(printf b%.0s {1..64})
check_version() { [[ $(cat "$1") == "$2" ]]; }
package() {
  mkdir "$work/next"
  printf '%s' "$1" >"$work/next/chrome"
  chmod 700 "$work/next/chrome"
  echo "$2" >"$work/next/.t3os-sha256"
}
package original "$before"
check_archive "$work/next/chrome" 8 "$(sha256sum "$work/next/chrome" | cut -d' ' -f1)"
if check_archive "$work/next/chrome" 8 "$before"; then exit 1; fi
if check_archive "$work/next/chrome" 9 "$before"; then exit 1; fi
ln -s "$work/next" "$work/redirect"
if chrome_digest "$work/redirect" "$EUID"; then exit 1; fi
activate_chrome "$work/next" "$work" "" original
package replacement "$after"
if activate_chrome "$work/next" "$work" "$before" bad; then exit 1; fi
[[ $(chrome_digest "$work/chrome" "$EUID") == "$before" ]]
if activate_chrome "$work/next" "$work" "$after" replacement; then exit 1; fi
activate_chrome "$work/next" "$work" "$before" replacement
[[ $(chrome_digest "$work/chrome" "$EUID") == "$after" ]]
[[ $(chrome_digest "$work/.t3os-previous-$before" "$EUID") == "$before" ]]
target="$work/playwright-$after"
playwright_paths "$work" "$target"
touch "$target"
if playwright_paths "$work" "$target"; then exit 1; fi
rm "$target"
mkdir -p "$target/node_modules/.bin"
ln -s "$work/playwright-$after/../../outside/node_modules" "$work/node_modules"
if playwright_paths "$work" "$target"; then exit 1; fi
ln -sfn "$target/node_modules" "$work/node_modules"
ln -s /bin/true "$target/node_modules/.bin/playwright"
printf 'locked' >"$work/lock"
cp "$work/lock" "$target/package-lock.json"
if playwright_matches "$work" "$target" "$work/lock"; then exit 1; fi
ln -sfn ../runner "$target/node_modules/.bin/playwright"
touch "$target/node_modules/runner"
chmod 700 "$target/node_modules/runner"
playwright_matches "$work" "$target" "$work/lock"
if playwright_matches "$work" "$work/playwright-$before" "$work/lock"; then exit 1; fi
printf 'drift' >"$target/package-lock.json"
if playwright_matches "$work" "$target" "$work/lock"; then exit 1; fi
echo 'Package verification, Playwright paths, upgrade and rollback passed'
