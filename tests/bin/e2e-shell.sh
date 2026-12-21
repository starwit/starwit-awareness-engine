#!/usr/bin/env bash
# Starts an interactive shell for an e2e cluster: usage e2e-shell.sh <cluster> <kubeconfig> <kube-cache-dir>
# The e2e settings are applied *after* the user's rc file, which may set KUBECONFIG itself (e.g. kubectx setups).
set -euo pipefail

CLUSTER="$1"
KUBECONFIG_FILE="$2"
CACHE_DIR="$3"
BIN_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/.bin"
RC_DIR="$(dirname "$KUBECONFIG_FILE")/shell-$CLUSTER"
mkdir -p "$RC_DIR"

E2E_SETTINGS="export KUBECONFIG='$KUBECONFIG_FILE'
export KUBECACHEDIR='$CACHE_DIR'
export PATH='$BIN_DIR':\"\$PATH\"
export E2E_CLUSTER='$CLUSTER'"

USER_SHELL="${SHELL:-/bin/bash}"
case "$(basename "$USER_SHELL")" in
  bash)
    {
      echo '[ -f ~/.bashrc ] && . ~/.bashrc'
      echo "$E2E_SETTINGS"
      echo "PS1=\"(e2e:$CLUSTER) \$PS1\""
    } > "$RC_DIR/bashrc"
    exec "$USER_SHELL" --rcfile "$RC_DIR/bashrc" -i
    ;;
  zsh)
    {
      echo "ZDOTDIR='${ZDOTDIR:-$HOME}'"
      echo '[ -f "$ZDOTDIR/.zshrc" ] && . "$ZDOTDIR/.zshrc"'
      echo "$E2E_SETTINGS"
      echo "PROMPT=\"(e2e:$CLUSTER) \$PROMPT\""
    } > "$RC_DIR/.zshrc"
    ZDOTDIR="$RC_DIR" exec "$USER_SHELL" -i
    ;;
  *)
    echo "warning: unsupported shell $USER_SHELL; e2e settings are passed as environment variables, your rc file may override KUBECONFIG" >&2
    eval "$E2E_SETTINGS"
    exec "$USER_SHELL" -i
    ;;
esac
