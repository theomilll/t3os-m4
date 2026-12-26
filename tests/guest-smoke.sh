#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
[[ $(uname -s) == Linux && $EUID != 0 ]]
. /etc/os-release
[[ $ID == ubuntu && $VERSION_ID == 26.04 ]]
case ${1-} in
  arm64) machine=aarch64; elf=AArch64 ;;
  amd64) machine=x86_64; elf='Advanced Micro Devices X86-64' ;;
  *) echo 'Expected arm64 or amd64' >&2; exit 1 ;;
esac
[[ $(uname -m) == "$machine" && $(dpkg --print-architecture) == "$1" ]]
package=$(bash stick/jq-plan.sh "$machine")
[[ $package == "jq:$1" ]]
[[ $(dpkg-query -W -f='${Architecture}' "$package") == "$1" ]]
export LC_ALL=C
file /usr/bin/jq
readelf -h /usr/bin/jq | grep -F "Machine:" | grep -F "$elf"
/usr/bin/jq --version
printf '{"native":true}\n' | /usr/bin/jq -e '.native'
PYTHONPATH=tests python3 -m unittest test_jq_plan test_dependency_plan test_installer.DevToolsTests \
  test_arch_regression test_agent_shell test_desktop test_desktop_mcp test_files \
  test_version.TextTests test_site.SiteTests.test_letter_is_the_one_in_the_readme \
  test_site.SiteTests.test_prompts_are_the_one_in_the_readme test_site.SiteTests.test_files_on_the_page_exist \
  test_doctor test_t3os test_guest_doctor test_guest_artifacts test_guest_browser test_install_guest test_workspace test_guest_controls \
  test_guest_host test_guest_updates test_private_check test_m4_cli test_m4_apt test_m4_release test_m4_platform test_m4_image \
  test_m4_boot test_m4_elf test_m4_abi test_vite_native test_m4_runtime test_m4_report test_m4_package
tests/test_chrome_package.sh
shellcheck --severity=warning dev/{install_chrome,chrome-package}.sh tests/{test_chrome_package,private-check}.sh stick/{jq-plan,install-linux-user}.sh tests/guest-smoke.sh \
  stick/root/usr/local/lib/t3os/{agent-shell.sh,panel}
