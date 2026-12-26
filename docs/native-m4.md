# Base M4 Mac mini candidate

**No native boot has been tested by this fork.** The supported test environment
is the [Ubuntu ARM64 VM](guest-setup.md). The experimental `t3os-m4` package
targets an existing Aurora Ubuntu 26.04 installation on the base M4 Mac mini
(`j773g`, `t8132`). It contains the T3 OS tools and application launcher.
Aurora supplies the operating system, kernel, drivers and boot components.

## Reproduce the VM checks

Use a prepared checkout. Review and commit changes first. Run one command at
a time as the regular user. No provider account is needed.

```sh
dev/guest health
python3 -B dev/m4 plan
dev/guest m4-test
dev/guest m4-package
dev/guest m4-kit
```

- `plan` prints the target, Ubuntu dependencies and pinned runtime versions.
- `m4-test` builds the package twice, compares the bytes and extracts it under
  a temporary directory. It reuses verified guest runtimes and Vite+ files.
  The normal native activation command must refuse the VM. The rehearsal
  runs a separate APT simulation against the guest and confirms the installed
  package database stays unchanged. It checks the ARM64 executables,
  bundled libraries and required system library versions. It also tests
  the clients, desktops, workspace protection and application recovery.
  The library report counts Vite+ files separately from the runtime archives.
- `m4-package` writes an ARM64 Debian package under `.local/` with a
  `.sha256` file. Keep its full Git commit and checksum together. The package has
  no maintainer scripts, agent binaries, host settings, logins or boot files.
- `m4-kit` builds the same package and a [read-only test](../native/TESTING.md).
  Verify both outputs on the Mac before sharing them.

  ```sh
  revision=$(git rev-parse HEAD)
  (cd .local && shasum -a 256 -c "t3os-m4-$revision.deb.sha256" "t3os-m4-$revision.tar.gz.sha256")
  ```

- `dev/guest m4-tour` records two WebKit sessions with dummy data.

If you have an existing Ubuntu 26.04 ARM64 test machine, you can build
the kit there without a Mac. As an ordinary user, export the reviewed
commit in a fresh directory. Git stamps the commit in `VERSION`.

```sh
set -eu
tests/private-check.sh "$(git rev-parse HEAD)"
work=$(mktemp -d)
git archive HEAD -o "$work/source.tar"
tar -xf "$work/source.tar" -C "$work"
python3 -B "$work/dev/build_m4.py" --kit "$work/test.tar.gz"
sha256sum "$work/test.tar.gz"
```

For the separate download checks, run the host storage preflight first.
Close workspaces, shells and desktop clients. Use the existing VM.

| Command | What to expect |
| --- | --- |
| `dev/guest check-updates` | Needs 6 GiB free in the guest. Checks signed indexes, the prebuilt Aurora kernel and publisher metadata without downloading the Ubuntu image. Leaves pins unchanged. |
| `dev/guest m4-fresh` | Needs 9 GiB free in the guest. Fetches about 779 MB of runtime archives, then Playwright and Vite+ dependencies. Tests use a new application directory. |
| `dev/guest m4-audit` | Needs 12 GiB free in the guest and 10 GiB above the host's 23 GB stop threshold. Downloads a 2.88 GB public ZIP, three pinned Python readers, signed indexes and a prebuilt kernel. Checks files and simulates APT changes without mounting the image or executing its contents. |

Keep the results of these tests separate from evidence collected on hardware.
The VM uses 4 KiB pages and software graphics. Its package tests use the
VM's system libraries. `m4-audit` separately checks the image's library
names, version definitions and 16 KiB load layouts against the pinned
tools. It reads files without loading them. Libraries that applications
open by name at runtime need a separate live test. APT simulation covers package
selection only. Physical drivers, first boot, login and model inference
are outside these tests.

## Pinned image and update checks

The reference is Aurora [Ubuntu Minimal build 51406500429](https://github.com/aurora-silicon/ubuntu-aurora/actions/runs/51406500429).
The [Beta catalog](https://github.com/aurora-silicon/aurora-distributions/blob/6b5216615ed8d4fe8da1f206890ffde8d191a7cd/site/installer/Profiles/ubuntu-minimal/channels/rc/catalog.json#L1693-L1732)
enables this model. The [build record](https://github.com/aurora-silicon/aurora-distributions/blob/6b5216615ed8d4fe8da1f206890ffde8d191a7cd/site/installer/profile-builds.json#L137-L144)
lists physical installation as pending.

For a small metadata-only check with OpenSSL 3 or newer, run
`python3 -B dev/m4_release.py --fetch`. For a local copy, give it
`--catalog catalog.signed.json --metadata installer-data-ubuntu-minimal.json`.
The optional `--payload FILE.zip` checks the part hashes and the complete
archive. The optional `--stub VERSION` tests a stub firmware version given by
the Aurora installer. A macOS version alone cannot determine this value.

When changing pins, compare the [catalog key](https://github.com/aurora-silicon/aurora-distributions/blob/6b5216615ed8d4fe8da1f206890ffde8d191a7cd/keys/catalog.ed25519.pub)
with the [installer trust root](https://github.com/aurora-silicon/aurora-installer/blob/320028f490d8e69b3478e13c40a53f9ba413392b/macOS/Release/trust-root.ed25519.pub).
Verify the signed catalog, release digests, board, partition layout, Ubuntu
and Aurora keyrings and [package policy](https://github.com/aurora-silicon/ubuntu-aurora/blob/be0bc74335c507b8a77993522deab16abe7d7a4a/docs/images.md)
before accepting a new snapshot. Rerun the full audit. The installer can
offer a newer image than this pinned reference.

The reference image contains kernel `7.3.0-10-aurora`, a 16 KiB kernel with
`user4k=on` in GRUB. The audit checked three boot entries and 25 early
modules. The separate `7.3.0-12-aurora` kernel package changed the M4 device
tree. A mixed boot set failed the checks. For a staged copy, run
`python3 -B dev/m4_boot.py --help` for the required files.
Use `--kernel-only` for an extracted kernel package. Only a complete set can
check the initramfs and Stage 2. Never mix Aurora and [Gravity](gravity-integration.md)
boot files. Gravity's Fedora base needs separate packaging.

## Check an existing Aurora system

If you already run Aurora Ubuntu Minimal on a base M4 Mac mini, you can
test the application prerequisites without installing anything. Keep
macOS and the current boot settings intact. Do not install Linux to
submit a report.

1. Obtain a tester kit and a trusted SHA-256 for the same commit. Verify
   the full archive before extracting it into an empty directory. Stop
   if the hash differs. The checksum inside the archive covers the package
   only.
2. Review the [kit instructions](../native/TESTING.md) and the included
   Python files. In a normal Linux login session, open `t3os-m4-test` and
   run `python3 -IB check.py`. Leave the package uninstalled.
3. Look for `"status": "passed"` and `"install_plan": "simulated"`.
   If blocked, check the named stage. The VM should stop at
   `physical-machine`. Share the JSON only after reviewing it.

With an existing application installation, `t3os-m4 report` checks the
platform alone. A checkout also supports `python3 -B dev/m4 report`.
Neither command tests drivers or installs packages.

## In-person hardware gate

Stop here until the owner is at the Mac and explicitly approves a separate
hardware test. Never run the PC installer or its storage steps on this Mac.

1. Verify an independent backup, its recovery path, working local display
   and keyboard, and a way to recover if networking fails. Keep macOS and
   FileVault intact. Read Aurora's [recovery warning](https://github.com/aurora-silicon/aurora-distributions/blob/main/docs/whole-disk.md).
2. Review the current [installer releases](https://github.com/aurora-silicon/aurora-installer/releases)
   and [base Mini hardware reports](https://github.com/aurora-silicon/hardware-validation/blob/main/Platform/Mac-mini.md).
   Check the exact image and the installer's own capacity and firmware checks.
   Stop on an unsupported board, changed layout, missing recovery path or
   inadequate space. Never infer resize capacity from free bytes alone.
3. Leave installation and Recovery authorization to the owner. The only
   target for this package is **Ubuntu Minimal alongside macOS**. First
   verify that both systems can start and return to each other, then apply
   Aurora's current security updates and verify boot again.

## Application check on approved hardware

Only on the installed Linux system, use a regular login and the package from
the reviewed commit. Keep the expected SHA-256 from the builder separately.
Set `pkg` to the absolute path to that file and `sha` to its expected digest.
Verify the checksum before running any included code.

```sh
printf '%s  %s\n' "$sha" "$pkg" | sha256sum --check -
```

Stop if verification fails. Inspect the current package plan without root.

```sh
preview=$(mktemp -d)
dpkg-deb --extract "$pkg" "$preview"
"$preview/usr/bin/t3os-m4" check-package "$pkg" --sha256 "$sha"
apt-get -s --no-remove --no-install-recommends install "$pkg"
```

Review all upgrades and the disk estimate. Stop for removals, downgrades,
boot, network, storage or driver changes. Review index changes since the
rehearsal. If the owner approves that plan, use the same package and flags
with `sudo apt-get --no-remove --no-install-recommends install "$pkg"`.
Check APT's final proposal before accepting. Do not run the agent setup as root.

```sh
t3os-m4 check
t3os-m4 prepare --fetch-tools
t3os-m4 verify
t3os-m4 doctor
t3os-m4 run t3os info
t3os-m4 workspace start demo --desktop
t3os-m4 workspace attach demo
```

Detach with Ctrl+B, then D. Test `t3os-m4 workspace list`,
`t3os-m4 screen list` and reattach. Close the demo with
`t3os-m4 workspace close demo`. Use `t3os-m4 shell` for interactive tools or
`t3os-m4 mcp` for a local stdio client. No service, account or remote access
is registered automatically. WebKit is the default. Chrome is optional
and must already be installed separately on ARM64. Provider sign-in and
workspace trust belong to the owner.

## Acceptance and recovery

- [ ] Record the exact image, firmware requirements, running kernel, kernel
      page size and process page size separately. Verify the live device tree,
      hardware firmware handoff and storage access.
- [ ] Test Ethernet, Wi-Fi, USB, HDMI and GPU acceleration. Test two desktop
      sessions with dummy data, network disconnects and a full logout.
- [ ] Check the trusted remote route and a separate recovery route. Do not
      depend on a macOS process while Linux is running.
- [ ] Test an approved platform update and recovery with matching kernel,
      modules, device tree, initramfs and bootloader. Return to macOS and
      confirm access again.

For an application rollback, close all running workspaces and commands,
then run `t3os-m4 status`, `t3os-m4 use COMMIT` with the full previous ID and
`t3os-m4 verify`. Running `prepare` again can repair a damaged application
release. Retain previous tools and user files. If removing the application,
inspect `apt-get -s remove t3os-m4` first. Removing that package leaves
user data under `~/.local/share/t3os-m4`. It does not undo a platform
upgrade or remove Linux.
