#!/usr/bin/env bash
# AnimWall quick install: downloads the latest version and runs install.sh.
#
#   curl -fsSL https://git.example.com/owner/animwall/raw/branch/main/get.sh | bash
#   curl -fsSL …/get.sh | bash -s -- -c        # terminal mode
#
# The repository address below is set by tools/set-domain.sh.
set -euo pipefail

REPO_URL="${ANIMWALL_REPO:-https://git.example.com/owner/animwall}"
BRANCH="${ANIMWALL_BRANCH:-main}"
ARCHIVE="$REPO_URL/archive/$BRANCH.tar.gz"

dir="$(mktemp -d "${TMPDIR:-/tmp}/animwall.XXXXXX")"
trap 'rm -rf "$dir"' EXIT

echo "==> Downloading AnimWall from $ARCHIVE"
if command -v curl >/dev/null 2>&1; then
    curl -fsSL "$ARCHIVE" | tar -xz -C "$dir"
elif command -v wget >/dev/null 2>&1; then
    wget -qO- "$ARCHIVE" | tar -xz -C "$dir"
else
    echo "curl or wget is required." >&2
    exit 1
fi

src="$(find "$dir" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
if [[ ! -x "$src/install.sh" ]]; then
    echo "The archive does not contain install.sh." >&2
    exit 1
fi

# The script itself arrives through a pipe: give the installer the real
# terminal back so it can ask questions.
if { : </dev/tty; } 2>/dev/null; then
    bash "$src/install.sh" "$@" </dev/tty
else
    bash "$src/install.sh" "$@"
fi
