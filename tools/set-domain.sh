#!/usr/bin/env bash
# Writes your repository address into get.sh, the website and the README.
#
#   tools/set-domain.sh https://git.mydomain.com/owner/animwall
#
# The address is the page of the repository on your Git server (Gitea,
# Forgejo, GitLab…), without a trailing slash.
set -euo pipefail

if [[ $# -ne 1 || ! $1 =~ ^https?://[^/]+/.+ ]]; then
    echo "Usage: $0 https://git.mydomain.com/owner/animwall" >&2
    exit 2
fi
new="${1%/}"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
current="$(grep -oE 'ANIMWALL_REPO:-[^}]+' "$root/get.sh" | head -n 1)"
current="${current#ANIMWALL_REPO:-}"

for file in get.sh docs/index.html README.md; do
    python3 - "$root/$file" "$current" "$new" <<'PY'
import sys
path, old, new = sys.argv[1:]
text = open(path, encoding="utf-8").read()
open(path, "w", encoding="utf-8").write(text.replace(old, new))
PY
    echo "updated $file"
done
echo "Repository address: $new"
