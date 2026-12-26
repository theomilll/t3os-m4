# T3 OS M4 candidate

Use this environment for reviewed projects and disposable fixtures. Keep
credentials, personal data and private firmware outside the project.
Only the machine owner can approve a provider login or model request.

## Screens

Call `screen_info` before a GUI command. Both DISPLAY and XAUTHORITY need
to be set. Use `launch` if either is missing. Open HTTP or HTTPS pages with
`open_url`. Check the result with `windows` and `screenshot`. WebKit opens a
fresh profile for each window. Managed Chrome uses one profile per screen.
Both displays share a Linux user. Use them only for mutually trusted jobs.
Keep browser sandboxes enabled.
In `type_text`, a line break presses Return and can submit a form. Take a
new screenshot if the display changes during a capture.

## Tools

Use `t3os info` to see the application revision. Run `t3os doctor` for local
checks. Keep builds to two workers. Stop before free space falls below
4 GiB. The agent homes and projects live under the user's T3 OS directory.
Commands installed by `go install` and `cargo install` stay on the T3 OS
PATH across application updates. Use `t3os-m4 report` for a local check of
the platform. Review any report before sharing it.
Avoid changing system services, security controls and network settings.

## Recovery

Detach a named workspace with Ctrl+B, then D. From a local login, use
`t3os-m4 workspace list` and `t3os-m4 workspace attach NAME` to return to it.
Close all sessions before changing the active version. Use `t3os-m4 status`
to list available revisions and `t3os-m4 use COMMIT` to select a verified one.
This keeps projects and provider settings. Aurora owns the kernel, boot
files and firmware. Never run PC setup or recovery instructions on this Mac.
