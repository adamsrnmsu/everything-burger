#!/usr/bin/env bash
# Mutation testing of the lines a change added or modified: scripts/mutate-changed.sh [base]
#
# For each src/ Python file that differs from <base> (default main), run unclebob's
# mutator on the new-side lines of its hunks only (git diff -U0), never the whole
# file: each mutant reruns the suite. Fails when mutator fails for any file.
set -euo pipefail

base=${1:-main}
status=0
while IFS= read -r file; do
  [ -f "$file" ] || continue # deleted
  # "@@ -a,b +c,d @@": lines c .. c+d-1 (d defaults to 1, d=0 is a pure deletion)
  lines=$(git diff -U0 "$base" -- "$file" | sed -nE 's/^@@ -[0-9,]+ \+([0-9]+)(,([0-9]+))? @@.*/\1 \3/p' |
    awk '{n = ($2 == "") ? 1 : $2; for (i = 0; i < n; i++) printf "%s%d", (c++ ? "," : ""), $1 + i}')
  [ -n "$lines" ] || continue
  echo "mutate $file lines $lines"
  mutator --lines "$lines" "$file" || status=1
done < <(git diff --name-only "$base" -- 'src/*.py')
exit $status
