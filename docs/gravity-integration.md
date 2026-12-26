# Gravity boot on the base M4 Mac mini

**Source review only.** An older GRUB entry cannot restore the device tree
loaded before GRUB or the firmware loaded separately by the initramfs.
The [alpha board] is `j773g` (`j773gap`, chip `0x8132`), with minimum macOS
26.5 and system firmware 26.6.2. The profile reports sleep broken.

## Two boot.bin files

1. **Apple startup volume.** The [stage 1 build] supplies Mach-O variants.
   The [installer default] above 8 GiB is `graviton-128.macho`. The installer
   [embeds the EFI system partition (ESP) UUID and template chainload path]
   in the stub's `boot.bin`. [Paired Recovery] registers it with `kmutil`.
   [Installer repair] preserves the variables when rebuilding this file.
   Keep stage 1 and its recovery outside Ubuntu package hooks.
2. **Linux ESP.** [KIWI] writes `graviton/boot.bin`. The [RPM configuration]
   and [assembler] at the [RPM source pin] combine Graviton stage 2, Apple device trees,
   compressed `u-boot-nodtb.bin` and filtered configuration, in that order.
   [Boot packages] and the [workstation profile] imply U-Boot → ARM64 EFI
   → GRUB with Boot Loader Specification entries → kernel and initramfs.
   The actual EFI executable, shim use and template `next_object` remain unverified.
3. **Early firmware.** The [board collector] packages Wi-Fi, Bluetooth,
   available factory calibration and ASMedia firmware. The [layout flags]
   must place [vendorfw/firmware.cpio] and the separate [raw archive]
   `gravity/all_firmware.tar.gz` on the ESP. [Before udev], dracut uses
   an existing `/vendorfw` or reads the CPIO via the [chosen ESP PARTUUID].
   Missing partition metadata can skip loading with a success status. [Cleanup] copies
   files and manifest into tmpfs at the real root's `/lib/firmware/vendor`.
   Keep both archives, calibration and manifests local.

## Ubuntu 26.04 ARM64 proposal

The Ubuntu file lists confirm hook and module paths only. Package roles
below are proposed. No Ubuntu build or boot was tested.

| Owner | Contract checked against Gravity |
| --- | --- |
| Versioned image, modules and device trees | For one kernel release K, depend on the [matching core and modules] plus extras. Ship `/boot/vmlinuz-K`, `/lib/modules/K` and its [dtb directory] together. Require `apple/t8132-j773g.dtb`, 16 KiB pages and the [M4 configuration]. Check built-ins before flagging missing modules, especially Apple NVMe and mailbox. |
| Firmware tools and [Ubuntu dracut] integration | Port [Gravity's dracut modules] and [early hooks], including VFAT and code pages. Build and inspect `/boot/initrd.img-K` for K. [Firmware refresh] re-extracts the raw archive, skips a missing archive and discards its backup on success. Require local inputs and disable optional network fetches. |
| Graviton, Gravity U-Boot and EFI | Preserve [bootloader requirements]. Replace Fedora's `/usr/lib64` paths and grubby symlink with explicit inputs for K. Verify [ARM64 GRUB modules], EFI placement and generated kernel/initrd pairs against the Ubuntu root layout. |

## Update and rollback

Gravity's [add/remove hook] follows device-tree selection. [RPM triggers]
also refresh bootloader and firmware inputs independently. Failures can be
ignored, including [kernel installation] and [removal]. The assembler keeps
one previous image as `boot.bin.old`. No coordinated restore is evident.

- Follow [Debian hooks] in `/etc/kernel/postinst.d` and `postrm.d`.
  Stage for the hook's K after dracut and before [grub2-common's zz-update-grub].
  Verify that `/etc/initramfs/post-update.d` also runs for standalone
  initramfs changes. Restage on bootloader, device
  tree or firmware changes too. Reject a wrong ESP, incomplete set or failed
  rebuild before switching the default.
- Retain the last booted set, including EFI files, stage 2, local firmware,
  GRUB entry, kernel, modules and initramfs. Block removal until a replacement
  boots. Recovery must restore the matching ESP files even if GRUB never
  starts. Interrupted writes and independent recovery remain unproven.

## Hardware checklist

Start only with separate approval and the owner physically present at the Mac.
A 4 KiB guest cannot validate these checks.

- [ ] Confirm board, firmware, backup and independent way back to macOS.
- [ ] Verify both stages, ESP identity, live device tree, NVMe root, firmware
      handoff and matching kernel/modules. Confirm native 16 KiB pages and
      check T3 agents and desktop sessions separately from 4 KiB process support.
- [ ] Check Ethernet, Wi-Fi, Bluetooth, USB input, HDMI and GPU acceleration.
- [ ] Verify an upgrade, a full rollback and return to macOS with access intact.

[alpha board]: https://github.com/GravityLinux/installer/blob/9ec73a8e862302f8264e04413781543235614be5/Sources/GravityCore/Boards/Profiles/J773g.swift#L5-L15
[stage 1 build]: https://github.com/GravityLinux/packages/blob/83d2086ce5ce11affe7091d3e05f1adb1fd43646/gravity-bootloader/gravity-bootloader.spec#L157-L185
[installer default]: https://github.com/GravityLinux/installer/blob/9ec73a8e862302f8264e04413781543235614be5/Sources/GravityCore/Boards/BoardProfile.swift#L73-L85
[embeds the EFI system partition (ESP) UUID and template chainload path]: https://github.com/GravityLinux/installer/blob/9ec73a8e862302f8264e04413781543235614be5/Sources/GravityCore/InstallerEngine.swift#L599-L605
[Paired Recovery]: https://github.com/GravityLinux/installer/blob/9ec73a8e862302f8264e04413781543235614be5/Sources/GravityCore/Stage2.swift#L190-L230
[Installer repair]: https://github.com/GravityLinux/installer/blob/9ec73a8e862302f8264e04413781543235614be5/Sources/GravityCore/InstallerEngine.swift#L979-L989
[KIWI]: https://github.com/GravityLinux/kiwi-descriptions/blob/b569bb218c29dc2d40563ba87a4c39a57078d34c/config.sh#L129-L175
[RPM configuration]: https://github.com/GravityLinux/packages/blob/83d2086ce5ce11affe7091d3e05f1adb1fd43646/gravity-scripts/update-graviton.sysconfig#L1-L4
[assembler]: https://github.com/GravityLinux/scripts/blob/6263e4a3ba32e341e64256d3ad3523743fcd2066/update-graviton#L40-L98
[RPM source pin]: https://github.com/GravityLinux/packages/blob/83d2086ce5ce11affe7091d3e05f1adb1fd43646/gravity-scripts/gravity-scripts.spec#L193-L196
[Boot packages]: https://github.com/GravityLinux/kiwi-descriptions/blob/b569bb218c29dc2d40563ba87a4c39a57078d34c/components/boot.xml#L8-L22
[workstation profile]: https://github.com/GravityLinux/kiwi-descriptions/blob/b569bb218c29dc2d40563ba87a4c39a57078d34c/platforms/workstation.xml#L42-L52
[board collector]: https://github.com/GravityLinux/installer/blob/9ec73a8e862302f8264e04413781543235614be5/Sources/GravityCore/Boards/J773gFirmware.swift#L186-L207
[layout flags]: https://github.com/GravityLinux/installer/blob/9ec73a8e862302f8264e04413781543235614be5/Sources/GravityCore/InstallerEngine.swift#L565-L588
[vendorfw/firmware.cpio]: https://github.com/GravityLinux/installer/blob/9ec73a8e862302f8264e04413781543235614be5/Sources/GravityCore/Firmware.swift#L34-L56
[raw archive]: https://github.com/GravityLinux/installer/blob/9ec73a8e862302f8264e04413781543235614be5/Sources/GravityCore/StubInstaller.swift#L217-L229
[Before udev]: https://github.com/GravityLinux/scripts/blob/6263e4a3ba32e341e64256d3ad3523743fcd2066/dracut/modules.d/99gravity-firmware/load-gravity-firmware.sh#L6-L57
[chosen ESP PARTUUID]: https://github.com/GravityLinux/scripts/blob/6263e4a3ba32e341e64256d3ad3523743fcd2066/functions.sh#L61-L94
[Cleanup]: https://github.com/GravityLinux/scripts/blob/6263e4a3ba32e341e64256d3ad3523743fcd2066/dracut/modules.d/99gravity-firmware/install-gravity-firmware.sh#L6-L17
[matching core and modules]: https://github.com/GravityLinux/packages/blob/83d2086ce5ce11affe7091d3e05f1adb1fd43646/kernel/kernel.spec#L1749-L1765
[dtb directory]: https://github.com/GravityLinux/packages/blob/83d2086ce5ce11affe7091d3e05f1adb1fd43646/kernel/kernel.spec#L2506-L2512
[M4 configuration]: https://github.com/GravityLinux/packages/blob/83d2086ce5ce11affe7091d3e05f1adb1fd43646/kernel/gravity.config#L1-L77
[Ubuntu dracut]: https://packages.ubuntu.com/resolute/arm64/dracut/filelist
[Gravity's dracut modules]: https://github.com/GravityLinux/packages/blob/83d2086ce5ce11affe7091d3e05f1adb1fd43646/gravity-scripts/gravity-scripts.spec#L170-L178
[early hooks]: https://github.com/GravityLinux/scripts/blob/6263e4a3ba32e341e64256d3ad3523743fcd2066/dracut/modules.d/99gravity-firmware/module-setup.sh#L22-L37
[Firmware refresh]: https://github.com/GravityLinux/scripts/blob/6263e4a3ba32e341e64256d3ad3523743fcd2066/gravity-fwupdate#L41-L90
[bootloader requirements]: https://github.com/GravityLinux/packages/blob/83d2086ce5ce11affe7091d3e05f1adb1fd43646/kernel/kernel.spec#L1787-L1796
[ARM64 GRUB modules]: https://packages.ubuntu.com/resolute/arm64/grub-efi-arm64-bin/filelist
[add/remove hook]: https://github.com/GravityLinux/packages/blob/83d2086ce5ce11affe7091d3e05f1adb1fd43646/gravity-scripts/15-update-graviton.install#L3-L20
[RPM triggers]: https://github.com/GravityLinux/packages/blob/83d2086ce5ce11affe7091d3e05f1adb1fd43646/gravity-scripts/gravity-scripts.spec#L143-L152
[kernel installation]: https://github.com/GravityLinux/packages/blob/83d2086ce5ce11affe7091d3e05f1adb1fd43646/kernel/kernel.spec#L4302-L4313
[removal]: https://github.com/GravityLinux/packages/blob/83d2086ce5ce11affe7091d3e05f1adb1fd43646/kernel/kernel.spec#L4372-L4379
[Debian hooks]: https://kernel-team.pages.debian.net/kernel-handbook/ch-update-hooks.html
[grub2-common's zz-update-grub]: https://packages.ubuntu.com/resolute/arm64/grub2-common/filelist
