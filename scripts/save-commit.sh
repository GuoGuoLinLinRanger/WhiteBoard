#!/usr/bin/env bash
# Save a commit now; the "Release pending commit" workflow publishes it later,
# one saved commit per run, oldest first, on a fixed schedule.
#
# Usage (from Git Bash, anywhere):
#   scripts/save-commit.sh -m "feat: add login page" <source> <dest-in-repo> [<source> <dest-in-repo> ...]
#   scripts/save-commit.sh --list         # show what's waiting
#   scripts/save-commit.sh --drop <id>    # delete a waiting commit
#
#   <source>        a file or folder anywhere on disk (snapshotted NOW)
#   <dest-in-repo>  where it should land in this repo, e.g. openby/app/login.tsx
#                   (for a folder source, the folder's contents go under this path)
#
# The snapshot is stored in pending/<id>/ (files/ + message) and pushed, so later
# edits to <source> do not change a commit you already saved.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
PENDING="pending"

# Same secret/junk filter as prepare-queue.sh.
SKIP_RE='(/\.git/|/node_modules/|/\.venv/|/venv/|/__pycache__/|/\.temp/|/dist/|/build/|\.env($|\.)|\.local\.|(^|/)secrets?|credential|\.pem$|\.key$|id_rsa|\.p12$|\.pfx$|\.keystore$)'

push_pending() {          # commit only pending/ (never `git add -A` in this repo)
  git add -A -- "$PENDING"
  git commit -q -m "$1" -- "$PENDING"
  git pull -q --rebase --autostash || { echo "pull failed; fix, then run: git push" >&2; exit 1; }
  git push -q
}

case "${1:-}" in
  --list)
    [ -d "$PENDING" ] || { echo "nothing pending"; exit 0; }
    n=0
    for d in $(ls -1 "$PENDING" | LC_ALL=C sort); do
      [ -f "$PENDING/$d/message" ] || continue
      n=$((n+1))
      files=$(find "$PENDING/$d/files" -type f | wc -l)
      printf '%2d. %s  (%s files)  %s\n' "$n" "$d" "$files" "$(head -1 "$PENDING/$d/message")"
    done
    [ "$n" -eq 0 ] && echo "nothing pending"
    exit 0 ;;
  --drop)
    id="${2:?usage: save-commit.sh --drop <id>}"
    [ -d "$PENDING/$id" ] || { echo "no pending commit $id" >&2; exit 1; }
    git rm -rq -- "$PENDING/$id"
    push_pending "chore: drop pending $id"
    echo "dropped $id"; exit 0 ;;
  -m) ;;
  *) sed -n '2,16p' "$0"; exit 1 ;;
esac

msg="${2:?missing commit message after -m}"; shift 2
[ $# -ge 2 ] && [ $(( $# % 2 )) -eq 0 ] || { echo "give <source> <dest-in-repo> pairs" >&2; exit 1; }

id="$(date -u +%Y%m%d-%H%M%S)-$$"
stage="$PENDING/$id/files"
mkdir -p "$stage"
copied=0; skipped=0
while [ $# -gt 0 ]; do
  src="${1%/}"; dest="${2#/}"; dest="${dest%/}"; shift 2
  case "$dest" in ""|..*|*/../*|"$PENDING"*|.git*|.github*|scripts*)
    echo "refusing destination: '$dest'" >&2; rm -rf "$PENDING/$id"; exit 1 ;; esac
  if [ -f "$src" ]; then
    if echo "/$dest" | grep -qiE "$SKIP_RE"; then echo "skipped (secret/junk): $dest"; skipped=$((skipped+1)); continue; fi
    mkdir -p "$stage/$(dirname "$dest")"; cp "$src" "$stage/$dest"; copied=$((copied+1))
  elif [ -d "$src" ]; then
    while IFS= read -r -d '' f; do
      rel="${f#"$src"/}"
      if echo "/$rel" | grep -qiE "$SKIP_RE"; then skipped=$((skipped+1)); continue; fi
      mkdir -p "$stage/$dest/$(dirname "$rel")"; cp "$f" "$stage/$dest/$rel"; copied=$((copied+1))
    done < <(find "$src" -type f -print0)
  else
    echo "source not found: $src" >&2; rm -rf "$PENDING/$id"; exit 1
  fi
done
[ "$copied" -gt 0 ] || { echo "nothing to save" >&2; rm -rf "$PENDING/$id"; exit 1; }
printf '%s\n' "$msg" > "$PENDING/$id/message"

push_pending "chore: queue pending $id"
echo "saved $id: $copied files ($skipped skipped) -> \"$msg\""
echo "waiting: $(ls -1 "$PENDING" | wc -l). It goes out on the next scheduled release."
