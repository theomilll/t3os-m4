# ARM64 backlog

The guest now has [native tools and runtimes](arm64-dependencies.md), two
tested browser engines, resumable workspaces and offline update and diagnostic coverage.
[Aurora Ubuntu](native-m4.md) is the first native candidate. The
[Gravity Linux research](gravity-integration.md) remains a fallback.
Use these briefs for follow-up work. Keep real provider logins out of tests.
Until the integration branch includes these tools, use the reviewed
`feat/m4-native-prep` commit as the starting point for each brief.

Paste these ground rules with one brief into a separate worktree. Follow `AGENTS.md` and `CONTRIBUTING.md`.
The lead controls the single guest, installs, heavy jobs and integration.
Keep work local. No secrets, host or service changes, pushes, paid calls or delegation.

## 1. Dependencies

- **Start** from `port/arm64-bootstrap`. Own `docs/arm64-dependencies.md`, `dev/ubuntu-tools.lock`, `dev/guest-artifacts.json` and their offline tests.
- **Needs** the resolver and the lead's `dev/guest check-updates` results. Compare the checked-in pins with the next available security updates. Trace each target download separately from build tools.
- **Test** ARM64 and AMD64 twice against fixed metadata. Compare plans, simulate apt in the guest through the lead and reject unknown targets or bad checksums before writes.
- **Stop** work on any tool lacking a verified native artifact. Keep the installer guard and flag x86-only tools.
- **Return** a package and artifact matrix with versions, sources, SHA-256 evidence, repeatable guest install plans and test results.

## 2. Agent sessions

- **Start** from `port/arm64-bootstrap`. Own only `tests/test_arm64_sessions.py` and `tests/test_guest_desktop.py`.
- **Needs** the lead to run the test in the existing Ubuntu ARM64 guest with Chrome, WebKit, Xvfb, Xvnc, Openbox and a disposable user. Stub Tailscale and keep displays local. Use dummy data only.
- **Test** reconnect after the desktop client dies and a new browser takes its display. Confirm that an expired screen ID cannot deliver input to the replacement. Test overlapping desktop commands with a nested agent. Close one display and confirm the other still receives the intended input. Check for leftover processes, sockets and session keys.
- **Stop** if isolation fails or GUI dependencies would leave less than 4 GiB free in the guest. Defer large installs.
- **Return** the test, teardown results and two sanitized captures outside Git. Mark any skipped live check.

## 3. CI and regression

- **Start** from `port/arm64-bootstrap`. Own only `tests/test_arch_regression.py` and `tests/fixtures/arch/`.
- **Needs** the resolver, dependency matrix and lead's manual workflow. Review scripts before testing. Stub downloads, writes and service calls.
- **Test** AMD64 against the pinned baseline and ARM64 against native selections. Cover `t3os-update-agents`, `t3os-doctor`, missing tools and unsupported targets. Check exit codes, messages and absence of unintended changes.
- **Stop** before dispatch, installation or publication. Ask the lead for approved runner results with machine and Debian architectures checked.
- **Return** fixtures and a per-commit pass/fail/skip table separating offline results from both hosted jobs. Link actual runs only.

## 4. Gravity integration research

- **Start** from `port/arm64-bootstrap`. Own only `docs/gravity-integration.md`.
- **Needs** the pinned GravityLinux installer, packages and kiwi-descriptions sources below. Read selected files only.
- **Test** the proposed Ubuntu package map against the pinned files. Resolve the unverified EFI target, shim and rollback assumptions using public metadata. Trace each artifact through install, kernel update and rollback. Flag missing evidence.
- **Stop** before kernel downloads, builds, firmware collection or native work. Never run an installer.
- **Return** a cited M4 Mac mini boot and firmware map, Ubuntu packaging gaps and a separate hardware test checklist.

### Initial source findings

- **Board.** The [alpha profile] identifies the base M4 as `j773g` (`j773gap`, chip `0x8132`) and requires system firmware 26.6.2 or later. [KIWI checks] for `t8132-j773g.dtb`.
- **Boot.** The installer uses [Graviton stage one]. It [records the EFI target] for chainloading and [registers the boot object] with `kmutil`. [Kernel update hooks] select the new device trees and rebuild the Graviton second stage. [KIWI writes it] to `/boot/efi/graviton/boot.bin`. Its [boot packages] include U-Boot, EFI GRUB, `kernel-16k` and `kernel-16k-modules-extra`.
- **Firmware.** [Device firmware and calibration stay local]. The installer [stages vendor files] in `vendorfw`. [Gravity's RPMs] use dracut and `/lib/firmware/vendor` for the initramfs handoff.
- **Ubuntu gap.** The RPM recipes leave Ubuntu support unverified. Map the 16 KiB kernel, matching modules and device trees to Debian packages. Identify hooks for rebuilding the initramfs and Graviton image together on upgrade and rollback.
- **Hardware gate.** Native boot, firmware loading, storage, networking, display drivers and application behavior on 16 KiB pages require separate owner approval and someone at the Mac. A guest pass cannot establish any of them.

[alpha profile]: https://github.com/GravityLinux/installer/blob/9ec73a8e862302f8264e04413781543235614be5/Sources/GravityCore/Boards/Profiles/J773g.swift#L5-L14
[KIWI checks]: https://github.com/GravityLinux/kiwi-descriptions/blob/b569bb218c29dc2d40563ba87a4c39a57078d34c/config.sh#L129-L138
[Graviton stage one]: https://github.com/GravityLinux/packages/blob/83d2086ce5ce11affe7091d3e05f1adb1fd43646/gravity-bootloader/gravity-bootloader.spec#L95-L98
[records the EFI target]: https://github.com/GravityLinux/installer/blob/9ec73a8e862302f8264e04413781543235614be5/Sources/GravityCore/InstallerEngine.swift#L599-L605
[registers the boot object]: https://github.com/GravityLinux/installer/blob/9ec73a8e862302f8264e04413781543235614be5/Sources/GravityCore/Stage2.swift#L227-L231
[Kernel update hooks]: https://github.com/GravityLinux/packages/blob/83d2086ce5ce11affe7091d3e05f1adb1fd43646/kernel/kernel.spec#L1787-L1796
[KIWI writes it]: https://github.com/GravityLinux/kiwi-descriptions/blob/b569bb218c29dc2d40563ba87a4c39a57078d34c/config.sh#L174-L175
[boot packages]: https://github.com/GravityLinux/kiwi-descriptions/blob/b569bb218c29dc2d40563ba87a4c39a57078d34c/components/boot.xml#L8-L22
[Device firmware and calibration stay local]: https://github.com/GravityLinux/installer/blob/9ec73a8e862302f8264e04413781543235614be5/README.md#L95-L97
[stages vendor files]: https://github.com/GravityLinux/installer/blob/9ec73a8e862302f8264e04413781543235614be5/Sources/GravityCore/InstallerEngine.swift#L585-L588
[Gravity's RPMs]: https://github.com/GravityLinux/packages/blob/83d2086ce5ce11affe7091d3e05f1adb1fd43646/gravity-scripts/gravity-scripts.spec#L63-L84
