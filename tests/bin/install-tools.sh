#!/usr/bin/env bash
# Makes k3d, helm and kubectl available. A tool already on PATH is used as is;
# a missing one is downloaded (pinned version) into tests/.bin.
# Set E2E_PINNED_TOOLS=1 to always use the pinned versions.
set -euo pipefail

K3D_VERSION="v5.9.0"
HELM_VERSION="v3.18.4"
KUBECTL_VERSION="v1.34.13"

BIN_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/.bin"
mkdir -p "$BIN_DIR"

case "$(uname -m)" in
  x86_64) ARCH=amd64 ;;
  aarch64|arm64) ARCH=arm64 ;;
  *) echo "unsupported architecture: $(uname -m)" >&2; exit 1 ;;
esac
OS="$(uname -s | tr '[:upper:]' '[:lower:]')"

have() {
  [[ -x "$BIN_DIR/$1" ]] && return 0
  [[ "${E2E_PINNED_TOOLS:-0}" == "1" ]] && return 1
  command -v "$1" >/dev/null 2>&1
}

fetch() {  # url target
  echo "downloading $1" >&2
  curl -fsSL --retry 3 -o "$2.tmp" "$1"
  chmod +x "$2.tmp"
  mv "$2.tmp" "$2"
}

if ! have k3d; then
  fetch "https://github.com/k3d-io/k3d/releases/download/${K3D_VERSION}/k3d-${OS}-${ARCH}" "$BIN_DIR/k3d"
fi

if ! have kubectl; then
  fetch "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/${OS}/${ARCH}/kubectl" "$BIN_DIR/kubectl"
fi

if ! have helm; then
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  echo "downloading helm ${HELM_VERSION}" >&2
  curl -fsSL --retry 3 "https://get.helm.sh/helm-${HELM_VERSION}-${OS}-${ARCH}.tar.gz" | tar -xz -C "$TMP"
  mv "$TMP/${OS}-${ARCH}/helm" "$BIN_DIR/helm"
fi

command -v docker >/dev/null 2>&1 || { echo "docker is required but not on PATH" >&2; exit 1; }
