# T3 OS v0.0.4 on ARM64

The first target is the agent environment in an existing Ubuntu 26.04 ARM64 VM.
Keep the AMD64 installer intact. Guest tests cannot establish native M4 boot or driver support.
The [Aurora Ubuntu candidate](native-m4.md) has separate package, image and rollback checks.

These are static findings from [pingdotgg/t3os v0.0.4](https://github.com/pingdotgg/t3os/tree/dcbf1566c10c0ebd4874b773055e65405cc8fd53).
Results below distinguish this fork’s tests from upstream behavior. In the first column, `/` denotes `stick/root/`.

The fork tests selected [v0.0.6](https://github.com/pingdotgg/t3os/releases/tag/v0.0.6)
fixes and [later desktop changes](https://github.com/pingdotgg/t3os/compare/808d72338a3f6459b57f8f6be5b9ac6f38ce233f...6672a51067a23b103beabfcda0e3a72b32d916af)
against the pinned baseline. Both browser engines passed web drag and drop,
multiline input, focus changes after accented text and function keys.
Closing an outer display keeps nested agents running. The guest keeps
displays local. The shell finds commands installed by Go and Cargo.

## Agent environment

| File and symbol | Upstream evidence | Result | ARM64 behavior and next check |
|---|---|---|---|
| `stick/install-linux-user.sh` lines 11–22 | Creates `$BIN` before requiring Linux `x86_64`. | Fork rejects ARM64 and unknown CPUs before creating the tool directory. Both fixtures pass. | Keep the guard. Map `aarch64` to `arm64` and `x86_64` to `amd64`. Reject unknowns before writes or downloads. |
| `/usr/local/lib/t3os/packages.sh` → `base_packages`, `add_github_source` | Requests jq, ripgrep, fd-find, hyperfine, golang-go and ffmpeg. First boot adds GitHub's CLI source and links `fd` to `fdfind`. | [13 native guest tools](arm64-dependencies.md) verified twice. Go and FFmpeg also ran natively. | Prefer guest APT. Verify candidates, installed architecture, ELF machine and version twice. |
| `stick/install-linux-user.sh` → `have`, `install_file`, `install_tarball` | Missing tools select `jq-linux-amd64`, Go `linux-amd64`, lazygit `Linux_x86_64`, musl `x86_64` builds of delta, fd, ripgrep, just and hyperfine, and GNU `x86_64` tokei v12.1.2. | Fork routes jq through `stick/jq-plan.sh`. AMD64 URL tested offline. Other listed downloads remain x86-only. | Require a verified native asset, archive path and digest per vendor. |
| Same script, lines 102–121 | [`yt-dlp_linux`](https://github.com/yt-dlp/yt-dlp#release-files) and [FFmpeg `linux64`](https://github.com/FFmpeg-Builds/FFmpeg-Builds#targets-variants-and-addins) omit the CPU name. | Both x86-only, including ffprobe. | The guest uses Ubuntu yt-dlp and FFmpeg. Check vendor names only if changing sources. |
| Same script, `tig` through `ccusage` | Extracts tig from APT. Vendors select fnm, Bun, Vite+, pnpm and OpenCode. Playwright fetches Chromium. | Tig and all listed CLI tools passed on ARM64. | Test Playwright on the pinned Chrome channel. Skip the extra Chromium download. |
| `/usr/local/sbin/t3os-firstboot` → `tools`, `claude`, `codex`, `t3code` | Runs vendor scripts and the staged installer. `try_tool_install` logs failures after retry. T3 starts with `--lan`. | Native CLIs verified. T3 served a disposable project on loopback. | Keep host services and credentials separate. No live model calls in tests. |
| `stick/desktop.sh` → `r`, `/usr/local/sbin/t3os-desktop-setup` | SSH reruns root setup, which changes group membership, generates Openbox and Codex configs, enables user units and fetches `google-chrome-stable_current_amd64.deb`. | The PC URL is AMD64 only. The guest uses WebKitGTK or a verified ARM64 Chrome package. Both passed. | Keep the PC setup separate. Test the private X11 guest path after package changes. |
| `/usr/local/lib/t3os/desktop_mcp.py` → `CHROME`, `open_url` | MCP sets `--user-data-dir` per space. Both MCP and `t3os-chrome.desktop` use the `google-chrome` wrapper for `/usr/bin/google-chrome-stable`. | MCP drove both engines. Separate Chrome profiles per screen, WebKit profiles per window, text entry and sandboxed Playwright passed. | Recheck browser isolation after upgrades. |
| `/usr/local/lib/t3os/agent-shell.sh` → `_t3os_key`, `desktop_mcp.py` → `display` | Generated `/etc/codex/managed_config.toml` and Claude settings set `BASH_ENV`. Session IDs map to X sockets via `by-key`. `T3OS_DISPLAY` overrides this. | Live ARM64 shell routing passed on both displays. | Cover reconnect after a daemon restart. |
| `/usr/local/bin/t3os-space` → `Spaces.start`, `Spaces.destroy` | Xvnc uses `:101`–`:140` and systemd user slices. `des` loads `libcrypto.so.3`. Start and teardown invoke Tailscale Serve. | Two live Xvfb sessions passed full-screen capture, stream, crash recovery and teardown. Detached workspaces kept their display. | Keep display sharing disabled in the guest. |

## PC installer and provisioning

| File and symbol | Upstream evidence | Result | ARM64 behavior and next check |
|---|---|---|---|
| `stick/build.sh` → `fetch_iso`, `fetch_layer`, `packages` | Host Python and xorriso use a pinned AMD64 ISO (`iso_name`, `iso_sha256`). Without a layer, stonking-updates `binary-amd64` supplies kernel and modules. | Both default paths target x86 only. | Skip media. Key future hashes, indexes and caches by target CPU. |
| `stick/build.sh` → `stage`, `maps` and `stick/grub.cfg` | Stages settings, `history.jsonl`, user installer, autoinstall and GRUB. Rewrites Casper's `install-sources.yaml` for the layer and replays ISO boot data. | `BASE_ISO` alone is insufficient. | Use tracked source only. Exclude generated media, credentials and flash steps. |
| `stick/layer.sh` → `in_root`, `grub`, `uefi` | Privileged Linux builder executes the ISO's programs in a chroot, checks Linux 7.0 fallback, `grub-pc` and `grub-efi-amd64` including its signed variant. | Default SquashFS contains x86 binaries. | Keep the guest's own packages. Never reuse the PC layer. |
| `stick/early.sh` → `target`, `stick/autoinstall.yaml` → `storage.layout` | Selects an internal disk of at least 30 GB, fills `@DISK@` for scaled LVM and has a `t3os.erase` branch. | Whole-disk installer. | Exclude both hooks and leave guest storage intact. |
| `stick/late.sh` → `curtin in-target` | Without the layer, installs `libpcsclite1` and `wpasupplicant` from `*_amd64.deb` plus staged kernel packages and updates GRUB. Replaces Netplan and enables services including `hw-watchdog-load.service` (AMD/Intel). | x86-only packages and PC policy. | Skip the overlay. Check guest plans leave boot, networking and services unchanged. |
| `/usr/local/lib/t3os/storage.sh` → `storage`, `make_swap`, `make_data_volumes` | First boot uses the root volume group for swap, XFS home and optional T3 data, then edits fstab. | Requires LVM and consumes free space. | Exclude provisioning. Check guest tasks use ordinary directories. |
| `t3os-firstboot` → `packages`, `packages.sh` → `kernel_package` | Full upgrade and GRUB update. `/etc/apt/sources.list.d/t3os-kernel.sources` restricts stonking to AMD64. `preferences.d/t3os-kernel` pins edge HWE and 7.3 packages. First boot ends in reboot. | PC kernel and update policy. | Preserve guest kernel, sources and update policy. Verify selected packages separately. |

## Updates, release inputs and tests

| File and symbol | Upstream evidence | Result | ARM64 behavior and next check |
|---|---|---|---|
| `/usr/local/bin/t3os` → `newest_copy`, `show_update`, `update` | Reads release instructions from `t3os.tar.gz` or cache and records history. `UPDATING.md` can direct agents to rerun desktop setup. | Guest mode reads the installed guide and directs updates to the host. | Offline release tests and a local rollback passed. Preserve this separation. |
| `/usr/local/bin/t3os-update-agents`, `t3os-update-agents.timer` | Hourly user job runs Codex update and Claude install latest, then checks versions. | Vendor chooses binaries. | Independent CLI failure fixtures passed. Keep the live timer off. |
| `bin/t3os-doctor` → `guest_probe` | Checks tool presence, browser and desktop access. | All 23 guest checks passed, including the local clock, Node startup and both agents' desktop and shell settings. | Pair diagnostics with the live browser and stack tests. |
| `tests/test_installer.py` → `DevToolsTests`, `tests/test_layer.py` → `LayerTests` | Fake uname returns `x86_64`. Fake ISO has the AMD64 filename. Upstream `ci.yml` tests Ubuntu 24.04 and macOS 26. | Fork checks native ARM64 jq and simulates AMD64 and unsupported targets. Hosted jobs pending. | Run both hosted jobs only after approval. Missing-tool fixtures pass locally. |
| [Upstream workflows](https://github.com/pingdotgg/t3os/tree/v0.0.4/.github/workflows) → `vm-install.yml`, `release.yml`, `bin/publish` | `tests/vm-install.sh` uses x86_64 QEMU, KVM, q35 and OVMF. Release verifies the tested layer hash. Git archive stamps `VERSION` and injects `stick/layer.sha256`. | Source tarball references one x86-only `t3os-packages.squashfs` and ships alongside `t3os-packages.txt`. | Keep upstream publishing disabled. Check guest tools independently of full-install tests. |
