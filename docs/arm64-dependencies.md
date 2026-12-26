# Ubuntu 26.04 guest dependencies

Use Ubuntu packages and the pinned ARM64 runtimes. Keep the PC installer,
third-party APT sources and vendor shell installers out. The optional Chrome
package serves both interactive windows and Playwright. Never install a foreign
architecture or change the host's package sources.

## Reproduce the selection

After checking storage, run `dev/guest check-updates` in the lead
checkout. It compares the package lock with signed ARM64 and AMD64
indexes. It also checks the ARM64 kernel, the publisher metadata for
the runtimes and Playwright, and Chrome's signed index. A new publisher version
appears as `"matches": false`. Review it separately. If a publisher changes
the checksum for the same version, the check fails. Other sources still
report their results. Installation requires the exact pins. The command never
installs an update or changes a pin. The AMD64 check reads package
metadata and does not run AMD64 binaries.

From the repository root, these read-only commands print package, architecture,
version and SHA-256. They require Python 3 and work offline.

```sh
python3 dev/ubuntu_tools.py plan arm64
python3 dev/ubuntu_tools.py plan amd64
python3 dev/guest_artifacts.py plan arm64
python3 tests/test_dependency_plan.py
```

The [guest setup](guest-setup.md#new-guest-only) includes
`dev/guest tools` to check the signed APT index, simulate and install the selected
packages. Use `dev/guest verify-tools` to check installed versions, ownership,
ELF architecture and command output without installing. The second install in
the ARM64 guest reported zero additions, removals and upgrades.

## Package evidence

[The package lock](../dev/ubuntu-tools.lock) records the version and both
architecture-specific SHA-256 values for each direct tool package. We used
Ubuntu's [Resolute archive](https://archive.ubuntu.com/ubuntu/dists/resolute/),
[updates](https://archive.ubuntu.com/ubuntu/dists/resolute-updates/) and
[security](https://archive.ubuntu.com/ubuntu/dists/resolute-security/), main and
universe, verified by APT against the Ubuntu archive keyring on 2026-12-26.
Both architecture indexes were checked. Only ARM64 binaries were executed.
APT resolves and authenticates transitive dependencies separately.

| Ubuntu package | Command | Package version | PC fallback avoided in the guest |
|---|---|---|---|
| jq | jq | 1.8.1-4ubuntu2.2 | GitHub Linux binary |
| ripgrep | rg | 15.1.0-1ubuntu1 | x86_64 musl archive |
| fd-find | fdfind | 10.3.0-2ubuntu1 | x86_64 musl archive. The doctor accepts fdfind. |
| git-delta | delta | 0.18.2-8 | x86_64 musl archive |
| lazygit | lazygit | 0.57.0+ds1-1 | Linux_x86_64 archive |
| just | just | 1.45.0-1 | x86_64 musl archive |
| tokei | tokei | 13.0.0-2 | v12.1.2 x86_64 GNU archive |
| hyperfine | hyperfine | 1.19.0-2ubuntu1 | x86_64 musl archive |
| tig | tig | 2.6.0-2 | Manual extraction of a deb |
| gh | gh | 2.46.0-4 | Extra GitHub package source |
| git-lfs | git-lfs | 3.7.1-1ubuntu0.1 | Ubuntu package on both paths |
| tmux | tmux | 3.6a-2ubuntu0.3 | Ubuntu package on both paths |
| btop | btop | 1.4.6-2 | Ubuntu package on both paths |

To refresh a changed entry, check `apt-cache --no-all-versions show PACKAGE:ARCH`
on each native runner after a successful signed index refresh. Compare Package,
Architecture, Version, Filename and SHA256. Review both targets together and
rerun the two plans and guest checks. Stop if an artifact is missing or the
versions diverge. Never downgrade a guest to match an old lock.

## User-local runtimes

The [runtime pins](../dev/guest-artifacts.json) include exact download sizes,
archive paths, expansion limits and publisher hashes. Check each entry against
the publisher before changing it. The npm packages use SHA-512 integrity.
The GitHub releases use SHA-256. The installer checks native AArch64 ELF
headers before activation. No npm postinstall scripts run during extraction.

| Command | Tested version | Verified archive |
|---|---|---|
| `codex` | 0.180.0 | [npm](https://registry.npmjs.org/@openai/codex/-/codex-0.180.0-linux-arm64.tgz) |
| `claude` | 2.1.358 | [npm](https://registry.npmjs.org/@anthropic-ai/claude-code-linux-arm64/-/claude-code-linux-arm64-2.1.358.tgz) |
| `t3` | 0.1.18 | [GitHub](https://github.com/pingdotgg/t3code/releases/download/v0.1.18/t3-0.1.18-linux-arm64.tar.gz) |
| `bun` | 1.5.0 | [npm](https://registry.npmjs.org/@oven/bun-linux-aarch64/-/bun-linux-aarch64-1.5.0.tgz) |
| `pnpm` | 12.31.0 | [GitHub](https://github.com/pnpm/pnpm/releases/download/v12.31.0/pnpm-linux-arm64.tar.gz) |
| `uv` | 0.14.0 | [GitHub](https://github.com/astral-sh/uv/releases/download/0.14.0/uv-aarch64-unknown-linux-gnu.tar.gz) |
| `opencode` | 2.6.7 | [npm](https://registry.npmjs.org/@opencode/cli-linux-arm64/-/cli-linux-arm64-2.6.7.tgz) |
| `ccusage` | 20.1.4 | [npm](https://registry.npmjs.org/@ccusage/ccusage-linux-arm64/-/ccusage-linux-arm64-20.1.4.tgz) |
| `fnm` | 1.39.0 | [GitHub](https://github.com/Schniz/fnm/releases/download/v1.39.0/fnm-arm64.zip) |
| `vp` | 1.12.0 | [GitHub](https://github.com/voidzero-dev/vite-plus/releases/download/v1.12.0/vp-aarch64-unknown-linux-gnu.tar.gz) |

The ten archives total about 743 MiB. The prepared guest also uses Ubuntu's
Node.js 22.22.1, npm 9.2.0, Python 3.14, Rust 1.93, Go 1.26, FFmpeg 8 and
architecture-independent packages for cloc and yt-dlp. These and the display
packages follow signed Ubuntu updates separately from the direct CLI lock.
Vite+ initializes its own dependencies under guest state. Its version check
can trigger that download, so run setup before offline tests. Use the system
Node.js and pinned pnpm and leave shell profiles unchanged. The native Bun and
uv archives also provide `bunx` and `uvx`.

The [Vite+ native file lock](../dev/vite-native.json) covers its launcher
and six ARM64 add-ons. The launcher matches the pinned Vite+ executable.
For an update, verify the npm archive integrity for each add-on and compare
the extracted binary's size and SHA-256 with the installed file. Review
the versioned paths before accepting the new lock. Vite+ manages its own
JavaScript dependencies. This check covers the native files only.

Use `dev/guest runtimes` to stage new pins. Close active guest sessions and
run `dev/guest sync` to switch to a complete set. Keep previous tools until
rollback is no longer needed. `dev/guest stack-test` verifies the receipts and
actual CLI versions. Never copy login data into the guest or automatically
approve tools for a provider.

## Desktop

The guest uses Xvfb, Xauthority, Openbox, tint2, xterm, ImageMagick, xdotool,
xdg-utils and WebKitGTK 6 (2.52.6). Each display gets a fresh X cookie and
a transient systemd user slice. Each WebKit window has temporary web storage.
The graphics probes use Mesa software rendering. They cannot test a Mac GPU.

`dev/guest chrome` adds [Google Chrome stable](https://dl.google.com/linux/chrome/deb/dists/stable/main/binary-arm64/Packages)
159.0.8154.112-1 for ARM64. The [installer](../dev/install_chrome.sh) checks
the 141,972,020-byte package against its SHA-256 pin and verifies the package
architecture and version. To refresh [the pin](../dev/chrome-arm64.lock), verify the signed repository metadata
with [Google's signing key](https://www.google.com/linuxrepositories/), match
the index hash, then review the ARM64 package URL, size and digest. Extract
only the selected payload into the guest. Keep the VM's package sources,
update services and sandbox policy unchanged.
If the report says `"pin_indexed": false`, Google no longer lists that
Chrome build in the current stable index. Check a replacement before
updating the lock. A version difference never authorizes an upgrade.

The [Playwright lock](../dev/playwright/package-lock.json) pins 1.66.1 and
the npm integrity hashes. Use the installed Chrome channel with the sandbox
enabled. Each screen has a separate disposable profile. Windows on that screen
share cookies and storage. `dev/guest chrome-test` checks the pins, namespace
and seccomp sandboxing, trusted clicks and separate Playwright contexts in
headless and visible modes.

Run `dev/guest desktop-test` for MCP interaction and crash recovery, and
`dev/guest webkit-test` to force the fallback. Use `python3 -B dev/test_bridge.py`
to check two independent stdio clients and the screen stream. The separate
`dev/guest sessions` fixture uses TigerVNC with Unix sockets, python3-xlib
and python3-pil. It stubs network sharing, the viewer and the panel.
Neither path exposes a VNC port.
