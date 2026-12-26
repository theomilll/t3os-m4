# T3 OS on Ubuntu ARM64

This fork runs the T3 OS agent tools in one disposable Ubuntu Server 26.04
ARM64 guest. The Mac controls the VM. All guest commands run as `tester`.
Keep real accounts, private projects and host credentials outside the guest.
There is no native Apple Silicon installer. If a VM already exists, go to
[Resume](#resume) in the checkout that owns it.

## New guest only

Use a local Git checkout on an Apple Silicon Mac with Python 3.9 or newer.
Keep the path short enough for [Lima's macOS socket](https://github.com/lima-vm/lima/blob/v2.3.2/pkg/instance/create.go#L37-L42).
Start with `dev/guest health`, then run `dev/guest check`. Neither command
downloads anything or starts the VM. A fresh setup needs 48.7 GB free
for the 22 GiB disk, 5 GB overhead and 20 GB reserve.

Review [the manifest](../dev/ubuntu-arm64.yaml), [the Lima release](https://github.com/lima-vm/lima/releases/tag/v2.3.2)
and [the tool pins](arm64-dependencies.md). If the check reports readiness
for a new guest, run these commands in order.

```sh
dev/guest bootstrap
dev/guest run t3os doctor
dev/guest report
```

`bootstrap` downloads the pinned tools, creates one VM and verifies the
installed revision. Lima and the VM stay under the ignored `.local/`
directory. The guest gets 4 vCPUs, 6 GiB of RAM and a test account. The
Mac shares no folders, credentials or devices. WebKit is included. The
tested guest had over 12 GiB free even with optional Chrome installed.

Stop on a checksum mismatch or an unexpected VM. A repeat of `bootstrap`
leaves an existing VM alone. Check `dev/guest report` for the last completed
step. A guest created before result tracking may have no creation record.

The pinned Ubuntu image needs a virtual disk of at least 3.5 GiB.
If the image expires, compare a replacement with Canonical's published
SHA256SUMS and review the manifest before updating its hash.

### Recover interrupted setup

- If creation stopped before the VM was complete, keep the partial directory.
  Confirm that no VM or project job is running and that this VM never held
  work. Only with the owner's approval, move the partial `.local/lima/t3os`
  directory to an unused location under `.local/` outside `lima/`. Check free
  space again before a fresh setup. Never replace an existing guest on resume.
- If creation finished but `Installed: missing` appears, inspect the setup
  failure. Once resolved, run `dev/guest setup` in the same VM.
- If verification failed, review the failing step and run `dev/guest verify`
  on the installed revision. Do not reinstall the guest to rerun a test.
- If the checkout changed the expected manifest or Lima version, check out
  the original reviewed commit in the lead checkout to pause the guest. Review the new pins before
  migrating. Never overwrite a VM configuration or executable to pass a check.

## Resume

Run these commands in the checkout that owns the VM.

```sh
git status -sb
dev/guest health
dev/guest run t3os info
dev/guest run t3os doctor
dev/guest shell
```

`health` leaves a stopped guest off. The other commands start it on demand.
Exit the shell to release the session. Use `dev/guest stop` to pause the VM.
The host can keep running T3 Code while the VM is off.

## Keep a job running

Import a copy of the tracked files at the current commit into a new guest
directory. Skip the first command to start with an empty directory.

```sh
dev/guest workspace import demo
dev/guest workspace start demo --desktop
dev/guest workspace attach demo
```

Press Ctrl+B, then D to detach. Run the attach command again to reconnect.
Keep the VM on while the job runs. Use `dev/guest workspace list` to see
active jobs and `dev/guest workspace close demo` to stop one. Closing ends the
processes and its desktop. Files stay in the guest. Starting the same name
reopens that directory. Drop `--desktop` for terminal work.

The guest copy has no Git metadata or host mounts. Import refuses existing
paths, links, private files and archives over 64 MiB. It cannot tell whether
all source is public. Review the commit before import. Guest edits never
sync back automatically. For a single disposable command, use
`dev/guest source python3 -B tests/test_guest_browser.py`. Its temporary
tree disappears on exit or after five minutes.

## Watch and control a screen

Use `dev/guest desktop` for a one-off shell with a private display, or keep a
named desktop open as above. In a second terminal, find the current screens.

```sh
dev/guest screen list
dev/guest capture 101
```

There are two slots, 101 and 102. A capture saves a PNG under `.local/`.
For video or input, select the full ID for the intended screen. It expires
when the screen closes. This example watches slot 101 for a minute with
ffplay on the host.

```sh
screen_id=$(dev/guest screen list | grep "^101-")
dev/guest screen watch "$screen_id" --seconds 60 | ffplay -autoexit -
```

To send one action to that screen, use one of these commands.

```sh
dev/guest screen click "$screen_id" 60 880
dev/guest screen key "$screen_id" Escape
printf '%s' 'sample text' | dev/guest screen text "$screen_id"
```

To connect a local stdio MCP client, use the absolute path to `dev/guest`
with the single argument `mcp`. Keep registration manual. Each client gets
its own X cookie and window manager. Both desktops use one Linux account.
They prevent accidental input and storage mix-ups. Do not use them for
mutually untrusted work. Neither screen listens on a TCP port.

WebKitGTK uses a new profile per window. `dev/guest chrome` installs the
optional pinned ARM64 Chrome and Playwright packages inside the guest.
Chrome windows on one display share a profile until the display closes.
See [package sources and refresh rules](arm64-dependencies.md).

## Verify, change and recover

```sh
dev/guest smoke
dev/guest sync
dev/guest verify
python3 -B dev/test_bridge.py
dev/guest sessions
dev/guest tour
```

- Run from a reviewed commit. `sync` stages the tracked guest files and
  switches the installed version without downloading. If runtime pins
  change, run `dev/guest runtimes` first. For new Ubuntu dependencies or
  Vite+ initialization, review the plan and run `dev/guest setup`.
- `verify` checks the installed revision, native tools, loopback T3 server,
  Codex and Claude Code, and two live desktops. If Chrome is installed it
  also tests Playwright headless and on screen, then forces the WebKit
  fallback. `verify --stop` shuts down the idle guest after testing.
- The bridge test uses two host clients. It replaces one desktop and
  checks that the old screen ID no longer accepts input. `sessions` runs the separate
  TigerVNC fixture over Unix sockets. `tour` records two dummy sessions
  to a local MP4. Keep captures, recordings and raw logs out of Git.
- `dev/guest report` prints local JSON without starting the VM. It shows
  whether the installed revision matches HEAD and the last result of each
  recorded check. A result for a different commit cannot count as a pass
  for HEAD. Review the JSON before sharing it. Nothing is sent automatically.
- To roll back the application, run `dev/guest sync COMMIT` with a reviewed
  compatible commit hash whose runtimes are staged. Check `dev/guest run t3os info`.
  Run `dev/guest sync` to return to HEAD. Work, settings and system packages
  are kept. A source rollback cannot undo package upgrades.

Close workspaces, shells and desktop clients before maintenance. Serialize
heavy work with `dev/guest lock COMMAND [ARGS...]`. If interrupted, inspect
`lsof .local/heavy.lock .local/sessions.lock` and the original terminal.
The OS releases locks on exit. Never unlink a lock. If the workspace probe
reports `unknown`, check jobs from an existing session. Only after ruling out
active work, use `dev/guest sync --recover` to repair guest tools or
`dev/guest stop --recover` for a graceful stop. Both refuse a confirmed
active workspace. Keep data unless the owner approves removal.

## Tested scope

The baseline is [v0.0.4](https://github.com/pingdotgg/t3os/tree/dcbf1566c10c0ebd4874b773055e65405cc8fd53).
The guest ran Ubuntu 26.04.1, Linux aarch64, arm64 packages, systemd and
4096-byte pages on 4 vCPUs and 6 GiB of RAM. `dev/guest health` reports the
installed commit and most recent test results. See the
[compatibility table](arm64-compatibility.md), [backlog](arm64-backlog.md)
and [Gravity hardware gates](gravity-integration.md).

Tests use local fixtures. They do not sign into a provider, send prompts,
register a service or test native boot. The PC installer guard stays in place.
Hosted CI and full PC installation are separate checks.

## Manual CI

The [workflow](../.github/workflows/guest.yml) uses the
[Ubuntu ARM64 and AMD64 runners](https://docs.github.com/en/actions/reference/runners/github-hosted-runners).
Before dispatch, check repository permissions, approval and the Actions
budget. Once the workflow is on the default branch, choose **Actions →
Ubuntu guest tools → Run workflow** and select the reviewed branch.
Match the run SHA to `git rev-parse HEAD` and check both jobs.
