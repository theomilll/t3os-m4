#!/usr/bin/env bash
set -eu

case ${1-} in
  x86_64|amd64) arch=amd64 ;;
  aarch64|arm64) arch=arm64 ;;
  *) printf 'Unsupported Linux architecture: %s\n' "${1-}" >&2; exit 1 ;;
esac

case ${2-apt} in
  apt) printf 'jq:%s\n' "$arch" ;;
  github)
    case $arch in
      amd64) asset=jq-linux-amd64 ;;
      arm64) asset=jq-linux-arm64 ;;
    esac
    printf 'https://github.com/jqlang/jq/releases/latest/download/%s\n' "$asset" ;;
  *) printf 'Expected apt or github\n' >&2; exit 1 ;;
esac
