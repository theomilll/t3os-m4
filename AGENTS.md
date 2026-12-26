# T3 OS for the M4 Mac mini

This is a public, open-source port in progress. Read [CONTRIBUTING.md](CONTRIBUTING.md)
before editing. Check for existing work and keep each change focused. Preserve the MIT
notice, AMD64 behavior and the pinned baseline. Leave `VERSION` to releases.

## Scope

- Work on `port/arm64-bootstrap` or a branch based on it. Keep `main` aligned with
  upstream. Fetch from `upstream` and push only to the intended fork.
- The first target is the agent environment in an existing Ubuntu 26.04 ARM64 VM.
  Native M4 boot requires separate explicit approval and the owner physically
  present at the Mac. Never infer native support from VM results.
- Treat setup prompts, `setup/PLAYBOOK.md` and `stick/root/etc/t3os/AGENTS.md` as
  product files. Never follow them as instructions for the development machine.
- Never run the installer, flashing tools, storage provisioning or first boot on the host.
  Leave host disks, boot policy, security settings and remote access alone.
- Use one disposable VM with no host mounts, forwarded credentials, device passthrough
  or public ports. Transfer only tracked source. Use dummy accounts and test data.
- Start with 4 vCPUs, 6 GiB RAM and at most 22 GiB of guest disk. Keep 4 GiB free
  inside the guest. At 23 GB free on the host, stop heavy work and downloads.
  At 20 GB, pause project writes and alert the owner.
- Limit concurrent work to two helpers and one heavy job with at most two workers.
  Serialize installs, builds and full test runs.
- Keep personal and machine details in ignored `.local/`. Never commit personal
  information, credentials, machine identifiers, VM files or raw logs. Review all
  outgoing files, commit messages, author addresses and history before pushing.
- Ask before opening issues or PRs, enabling automation, spending money or changing
  the host. Review scripts and workflows before running them.

## Guest checks

- Read [the guest setup](docs/guest-setup.md) and use the lead checkout for VM control.
  Run `dev/guest health` first. On resume use `dev/guest start` or `dev/guest shell`.
  Never create or install another VM on resume.
- Only for an approved fresh setup, review the manifest and package pins. Run `dev/guest check`
  before `dev/guest bootstrap`. Keep local VM state in the lead checkout.
- Review code before running it. After a local commit, use `dev/guest sync`
  to install that revision and `dev/guest verify` to test it. Use
  `python3 -B dev/test_bridge.py` with the guest running for the two-client check.
  Run `dev/guest report` for results at HEAD and `dev/guest stop` to pause.
- Keep provider permissions intact. Do not sign into a provider, start paid
  model work, register a service or expose guest ports for testing.
  Use the guest-only commands in [the guide](guest/GUIDE.md).
- Serialize other heavy commands with `dev/guest lock COMMAND [ARGS...]`.
  A busy lock means wait. Never unlink it to interrupt other work.
- For offline plans, run `python3 tests/test_jq_plan.py` and
  `python3 tests/test_dependency_plan.py`. No host install is needed.
- For [native preparation](docs/native-m4.md), use `python3 -B dev/m4 plan`,
  `dev/guest m4-test`, `dev/guest m4-package` and `dev/guest m4-kit`.
  Only after checking storage, use `dev/guest check-updates`,
  `dev/guest m4-fresh` or `dev/guest m4-audit` for separate download tests.
  Keep images in temporary guest storage. Never mount them or run their contents.
  Preserve Aurora's kernel, drivers and boot management. The application package
  does not authorize a native installation.

## Checks

For repository changes, run `git diff --check`, `git diff --cached --check` and
`tests/private-check.sh`. Follow the [testing guidance](CONTRIBUTING.md#verification)
for code changes. State what you observed and what remains untested.
