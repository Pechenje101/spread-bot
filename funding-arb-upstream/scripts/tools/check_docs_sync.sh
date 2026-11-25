#!/usr/bin/env bash
# Regenerate docs/*.md from web content and fail if the tree is out of date.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
npx --yes tsx scripts/tools/export_docs_md.mts >/dev/null
# -c core.fileMode=false: trees extracted from tarballs or chmod'ed by
# sandboxes carry mode-only diffs (content identical, 0 insertions) —
# those must not fail the check. Only CONTENT drift is a sync failure.
if ! git -c core.fileMode=false diff --quiet -- docs/; then
  echo "docs/ is out of sync with web/src/content/docs — run: npx tsx scripts/tools/export_docs_md.mts" >&2
  git -c core.fileMode=false diff --stat -- docs/ >&2
  exit 1
fi
echo "docs/ in sync"
