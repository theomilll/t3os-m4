# shellcheck shell=bash
# Codex uses BASH_ENV. Bash skips it when stdin is a socket, and Claude passes
# one for commands with a heredoc, so its SessionStart hook also sources this
# file before each command. Use only builtins, even on repeats.
# A nested agent inherits both session IDs; T3OS_AGENT comes from the inner agent's
# own settings, so use it to pick the inner session ID.
case ${T3OS_AGENT:-} in
  claude) _t3os_key=${CLAUDE_CODE_SESSION_ID:-} ;;
  codex) _t3os_key=${CODEX_THREAD_ID:-} ;;
  *) _t3os_key=${CLAUDE_CODE_SESSION_ID:-${CODEX_THREAD_ID:-}} ;;
esac
_t3os_dir=/tmp/t3os-spaces
if [[ -n ${T3OS_GUEST_ROOT:-} ]]; then
  _t3os_dir=${T3OS_SPACES:?missing guest session directory}
  export NODE_PATH="${NODE_PATH:-${T3OS_GUEST_ROOT%/releases/*}/node_modules}"
  if [[ :$PATH: != *":$T3OS_GUEST_ROOT/bin:"* ]]; then
    export PATH="$T3OS_GUEST_ROOT/bin:$T3OS_GUEST_ROOT/runtime-bin:${T3OS_GUEST_ROOT%/releases/*}/node_modules/.bin:$PATH"
    if [[ -f /opt/google/chrome/.t3os-sha256 ]]; then
      export PATH="$T3OS_GUEST_ROOT/chrome-bin:$PATH"
    fi
  fi
fi
if [[ $_t3os_key =~ ^[a-zA-Z0-9-]{1,64}$ ]]; then
  # Older T3 servers can still pass the shared viewer's DISPLAY to agents.
  # Keep explicit displays such as SSH forwarding and xvfb-run.
  if [[ -n ${T3OS_DISPLAY:-} ]]; then
    export DISPLAY="$T3OS_DISPLAY"
  elif [[ ${DISPLAY:-} == :99 ]]; then
    unset DISPLAY
  elif [[ -n ${T3OS_SCREEN:-} && ${DISPLAY:-} == "${T3OS_SCREEN#* }" &&
    ${T3OS_SCREEN% *} != "$_t3os_key" ]]; then
    unset DISPLAY # inherited from the outer agent, not set explicitly
    if [[ -n ${T3OS_GUEST_ROOT:-} ]]; then
      unset XAUTHORITY T3OS_SCREEN
    fi
  fi
  if [[ -z ${DISPLAY:-} && -r $_t3os_dir/by-key/$_t3os_key ]] &&
    read -r _t3os_display <"$_t3os_dir/by-key/$_t3os_key" &&
    [[ $_t3os_display =~ ^:1[0-9][0-9]$ && -S /tmp/.X11-unix/X${_t3os_display#:} ]]; then
    export DISPLAY="$_t3os_display" T3OS_SCREEN="$_t3os_key $_t3os_display"
    if [[ -n ${T3OS_GUEST_ROOT:-} ]]; then
      if read -r _t3os_auth <"$_t3os_dir/auth-$((10#${DISPLAY#:} - 100))"; then
        export XAUTHORITY="$_t3os_auth"
      else
        unset DISPLAY T3OS_SCREEN XAUTHORITY
      fi
    fi
  fi
fi
unset _t3os_key _t3os_display _t3os_dir _t3os_auth
