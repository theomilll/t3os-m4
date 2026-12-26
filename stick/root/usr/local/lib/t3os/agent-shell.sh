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
  if [[ -d $T3OS_GUEST_ROOT/node_modules ]]; then
    export NODE_PATH="$T3OS_GUEST_ROOT/node_modules"
  else
    export NODE_PATH="${NODE_PATH:-${T3OS_GUEST_ROOT%/releases/*}/node_modules}"
  fi
  if [[ :$PATH: != *":$T3OS_GUEST_ROOT/bin:"* ]]; then
    export PATH="$T3OS_GUEST_ROOT/bin:$T3OS_GUEST_ROOT/runtime-bin:$NODE_PATH/.bin:$PATH"
  fi
  if [[ :$PATH: != *":$T3OS_GUEST_ROOT/chrome-bin:"* &&
    ( -f /opt/google/chrome/.t3os-sha256 || ( -f $T3OS_GUEST_ROOT/M4 && -x /opt/google/chrome/chrome ) ) ]]; then
    export PATH="$T3OS_GUEST_ROOT/chrome-bin:$PATH"
  fi
  _t3os_state=${T3OS_GUEST_ROOT%/releases/*}/state
  export GOPATH="${GOPATH:-$_t3os_state/go}" CARGO_HOME="${CARGO_HOME:-$_t3os_state/cargo}"
  export GOBIN="${GOBIN:-$_t3os_state/go/bin}"
  for _t3os_bin in "$_t3os_state/go/bin" "$_t3os_state/cargo/bin"; do
    if [[ :$PATH: != *":$_t3os_bin:"* ]]; then
      export PATH="$PATH:$_t3os_bin"
    fi
  done
  unset _t3os_bin _t3os_state
fi
if [[ $_t3os_key =~ ^[a-zA-Z0-9-]{1,64}$ ]]; then
  # Older T3 servers can still pass the shared viewer's DISPLAY to agents.
  # Keep explicit displays such as SSH forwarding and xvfb-run.
  if [[ -z ${T3OS_GUEST_ROOT:-} && -n ${T3OS_DISPLAY:-} ]]; then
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
  if [[ -n ${T3OS_GUEST_ROOT:-} && -z ${DISPLAY:-} && -n ${T3OS_SCREEN:-} ]]; then
    unset XAUTHORITY
  fi
  _t3os_mapping=$_t3os_dir/by-key/$_t3os_key
  if [[ -z ${DISPLAY:-} && -O $_t3os_dir && ! -L $_t3os_dir && ! -L $_t3os_dir/by-key &&
    -f $_t3os_mapping && ! -L $_t3os_mapping && -r $_t3os_mapping ]] &&
    read -r _t3os_display <"$_t3os_mapping" &&
    [[ ${T3OS_SCREEN:-} != "$_t3os_key $_t3os_display" ]] &&
    [[ $_t3os_display =~ ^:1[0-9][0-9]$ && -S /tmp/.X11-unix/X${_t3os_display#:} ]]; then
    export DISPLAY="$_t3os_display" T3OS_SCREEN="$_t3os_key $_t3os_display"
    if [[ -n ${T3OS_GUEST_ROOT:-} ]]; then
      _t3os_record=$_t3os_dir/auth-$((10#${DISPLAY#:} - 100))
      if [[ -f $_t3os_record && ! -L $_t3os_record && -r $_t3os_record ]] &&
        read -r _t3os_auth <"$_t3os_record" &&
        [[ ${_t3os_auth%/*} == "$_t3os_dir" && -f $_t3os_auth && -r $_t3os_auth &&
          -O $_t3os_auth && ! -L $_t3os_auth ]]; then
        export XAUTHORITY="$_t3os_auth"
      else
        unset DISPLAY T3OS_SCREEN XAUTHORITY
      fi
    fi
  fi
fi
unset _t3os_key _t3os_display _t3os_dir _t3os_mapping _t3os_auth _t3os_record
