# T3 OS guest

Use the disposable workspace for test projects. Keep personal accounts, tokens,
private code and real browser profiles outside the guest. The host checkout owns
the port. Use `t3os guide screens`, `t3os guide tools` or `t3os guide recovery`.

## Screens

Use the desktop MCP tools. Call `screen_info` before starting a GUI app.
Open a page with `open_url`, or use `launch` for a guest program such as
`xterm`. Check `windows` and `screenshot` to see it. Use `click`, `key` and
`type_text` on this session's display. The shell hook sets DISPLAY and XAUTHORITY
together. If either is missing, use `launch`.
Use `env -u DISPLAY` inside an agent shell to run a child command without
the current screen.
In `type_text`, a line break presses Return and can submit a form. If the
screen changes during a capture, take a new screenshot before acting.

Use HTTP or HTTPS with `open_url`. Chrome windows on a screen share one
disposable profile. The other screen has its own profile. If Chrome is absent,
WebKit creates a fresh profile for each window. Both close with the session.
There is no VNC port. From the host, use `dev/guest screen list` to find the
current IDs. An ID expires when that display closes.
Run `t3os-space list` to see this command's screens. Two displays can run at
once. Both belong to one guest user, so use dummy data only.

## Tools

Run `t3os info` for the installed commit and `t3os doctor` for a local check.
Use Python with `uv`, Node.js with npm or pnpm, Bun, Go, Rust or the system
C compiler. Use `fd`, `rg`, `delta` and `tmux` in the shell. Keep builds to two
workers. Stop before the root filesystem falls below 4 GiB free.
Commands installed by `go install` and `cargo install` stay on the guest
PATH across application updates. Keep the host shell configuration intact.

With the optional Chrome package, use `google-chrome --headless` or run
Playwright with `channel: "chrome"` and `chromiumSandbox: true`. Use one
worker. Keep profiles disposable and leave the sandbox enabled.

Codex and Claude Code use separate guest settings. An installed CLI can still
need sign-in or workspace trust. Leave those decisions to the owner.
Never start a provider turn, expose the server or use an external account
for a test. Never copy host credentials into the guest.

## Recovery

In a named workspace, detach with Ctrl+B, then D. Reconnect from the host
with `dev/guest workspace attach NAME`. Closing the workspace ends its jobs
and keeps its files. A VM shutdown ends all sessions.

Leave system services, networking, storage, boot and package sources alone.
Close desktop clients and shells before stopping or updating. From the host
checkout run `dev/guest health`, then `dev/guest sync` to apply reviewed source.
Use `dev/guest stop` to pause and `dev/guest start` to bring back the same VM.
