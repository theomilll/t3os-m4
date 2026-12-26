# T3 OS M4 application test

This kit is for a base M4 Mac mini already running Aurora Ubuntu Minimal
26.04. Keep macOS installed. The kit cannot boot a Mac. Do not install Linux,
change partitions or change startup security to submit a test report.

## Check the release first

Compare the SHA-256 of the full archive with the value published for its
exact Git commit. A checksum inside an archive cannot establish who sent
it. Review the included Python files before running them. Stop if you did
not obtain the archive from a trusted source or if its digest differs.

## Read-only test

From the extracted folder, in an ordinary Linux login session, run

```sh
python3 -IB check.py
```

The checker verifies the application package and checks the platform.
On a matching machine it asks APT to simulate the installation against
the local package lists. It never installs a package, uses sudo, starts
a service or sends the report anywhere. Leave the package uninstalled.

A zero exit means the prerequisites and simulation passed. A blocked result
names the stage to review. A VM should stop at `physical-machine`. On macOS
or a different CPU, expect `linux-arm64`. If you see `user-account`, use a
regular local account in its own home directory.

If `install-plan` is blocked, review the reason with the owner.

| Reason | What to check |
| --- | --- |
| `apt-resolution` | A fresh system may lack current local package lists. The owner can review the indexes before another check. |
| `candidate-not-selected` | Check whether the same package is already installed. |
| `protected-change`, `removal-or-downgrade` | Stop. The plan would change protected packages, remove software or downgrade it. |
| `incomplete-plan`, `package-architecture`, `package-check` | Stop. The checker could not confirm a safe ARM64 package plan. |

A pass does not prove that the machine can boot or that all drivers work.

## Report a result

Review the JSON. Include it with the reproduction steps in a report to the
fork that supplied the kit, only if you choose to share it. Omit personal
data, raw logs, hardware identifiers, account details and network addresses.
Report security concerns privately using the fork's security policy.
