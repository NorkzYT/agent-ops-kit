#!/usr/bin/env bash
set -euo pipefail
script=$(realpath "$(dirname "$0")/kit-update.sh")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
unset REV
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=Test GIT_AUTHOR_EMAIL=test@example.org
export GIT_COMMITTER_NAME=Test GIT_COMMITTER_EMAIL=test@example.org
cd "$tmp"
git init -q source
mkdir source/scripts
cp "$script" source/scripts/
cp "$(dirname "$script")/../Makefile" source/
cp "$(dirname "$script")/check-public-files.py" source/scripts/
echo .env >source/.gitignore
commit() { git -C "$1" add -A; git -C "$1" commit -qm test; }
commit source
git clone -q source client
cd client
update() { bash scripts/kit-update.sh; }
blocked() { if update; then echo "Expected refusal" >&2; exit 1; fi; }
update
before=$(git rev-parse HEAD)
echo local >.env
echo new >../source/file
commit ../source
target=$(git -C ../source rev-parse HEAD)
preview=$(REV="$target" make kit-update)
[[ "$preview" == *"REV=$target"* && $(git rev-parse HEAD) == "$before" ]]
REV=$before blocked
touch dirty
REV=$target blocked
rm dirty
make kit-update REV="$target"
make public-check
[[ $(git rev-parse HEAD) == "$target" && $(cat .env) == local ]]
echo collision >../source/.env
git -C ../source add -f .env
commit ../source
if make -C ../source public-check; then echo "Expected tracked .env refusal" >&2; exit 1; fi
REV=$(git -C ../source rev-parse HEAD) blocked
[[ $(cat .env) == local ]]
touch divergent
commit .
blocked
git checkout -q --detach
blocked
