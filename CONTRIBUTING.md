# Contributing to the M4 Mac mini port

This port is a work in progress. The first milestone is getting the T3 OS agent
environment running in an Ubuntu ARM64 VM. A reproducible failure or a test of
someone else's fix is especially useful right now.

## Before you start

Search this fork's issues and pull requests. If someone is working on the same
problem, try their branch and share your results there. Link duplicates and mention
the commit where an old issue stopped reproducing.

- **Bugs.** Report one problem at a time. Include the commit, host and guest
  architectures, OS versions, steps, expected result and what actually happened.
  Remove personal details and secrets. Follow [SECURITY.md](SECURITY.md) for vulnerabilities.
  For VM tests, review the output of `dev/guest report`. For an existing
  Aurora system, use the [read-only check](docs/native-m4.md#check-an-existing-aurora-system).
  Include the relevant JSON if you choose to share it. Keep raw logs private.
- **Small fixes.** An obvious bug or incorrect instruction can go straight to a PR.
  For a larger fix, link a report that demonstrates the problem.
- **New work.** Open a proposal here first and agree on scope with a maintainer.
  Explain what the user needs and the smallest test that would prove it works.
  Avoid unrelated features, extra setup steps and parallel ways to do the same job.

## Pull requests

Target `port/arm64-bootstrap` in this fork. Use a short, plain title such as
`fix(doctor): report a missing tool in the guest`. Solve one problem per PR,
including the tests and documentation it needs. Leave unrelated cleanup for another PR.

Keep at most three PRs open, including drafts. Resolve conflicts promptly. If a PR
closes, address the feedback on that thread or link it from a focused replacement.
Avoid repeated pings and automated submissions.

Changes to installation, storage, networking, privileges, updates or `stick/root`
need maintainer review. Keep the existing AMD64 path working. Do not relax an
installer guard to get an ARM64 test to pass.

## Verification

Describe how you reproduced the problem, the commands you ran, what changed and
what you could not verify. Include sanitized before and after captures for UI
changes, or a short clip for timing issues. Attach evidence to the PR only.

For repository changes, run these checks and review the staged diff.

```sh
git diff --check
git diff --cached --check
tests/private-check.sh
```

For code changes, review the relevant scripts first. From a prepared checkout,
commit locally, run `dev/guest sync`, then `dev/guest verify`. Use
`python3 -B dev/test_bridge.py` for changes to the local desktop connection.
For a single test on a temporary copy of committed HEAD, use
`dev/guest source python3 -B tests/test_guest_browser.py`.

The broader upstream suite includes installer, image and network tests.
It requires separate review and an appropriately isolated Linux environment.
Keep these commands off the Mac and out of the restricted guest workflow.

```sh
python3 -m unittest discover tests
git ls-files -z '*.sh' | xargs -0 shellcheck --severity=warning
```

For architecture changes, show the ARM64 and AMD64 results and what happens on
an unsupported target. Identify which results came from fixtures or a VM.
Guest tests cannot establish native boot or driver support. Never run the PC
installer on your development machine.

These guidelines draw on [T3 OS](https://github.com/pingdotgg/t3os/blob/main/CONTRIBUTING.md)
and [T3 Code](https://github.com/pingdotgg/t3code/blob/main/CONTRIBUTING.md).
