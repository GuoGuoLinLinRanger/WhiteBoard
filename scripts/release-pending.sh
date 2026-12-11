#!/usr/bin/env bash
# Publish the OLDEST saved commit in pending/ as one commit with its saved message.
# Run by .github/workflows/release-pending.yml on a fixed schedule.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
PENDING="pending"

next=""
if [ -d "$PENDING" ]; then
  for d in $(ls -1 "$PENDING" | LC_ALL=C sort); do
    [ -f "$PENDING/$d/message" ] && { next="$d"; break; }
  done
fi
[ -n "$next" ] || { echo "nothing pending"; exit 0; }

src="$PENDING/$next/files"
mapfile -t dests < <(cd "$src" && find . -type f | sed 's#^\./##' | LC_ALL=C sort)
for rel in "${dests[@]}"; do
  mkdir -p "$(dirname "$rel")"
  cp "$src/$rel" "$rel"
done
msg="$(cat "$PENDING/$next/message")"
git rm -rq -- "$PENDING/$next"
git add -- "${dests[@]}"
if git diff --cached --quiet; then
  echo "pending $next changed nothing; removed it"; git commit -q -m "chore: clear pending $next"
else
  git commit -q -m "$msg"
  echo "released $next: ${#dests[@]} files -> \"$msg\""
fi
git pull -q --rebase
git push -q
