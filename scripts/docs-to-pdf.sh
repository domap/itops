#!/usr/bin/env bash
# Convert a Markdown doc with Mermaid diagrams to PDF.
#   1. mermaid-cli renders each ```mermaid block to an SVG and rewrites the Markdown to reference it
#   2. md-to-pdf prints the rewritten Markdown to PDF with headless Chrome
# Usage: scripts/docs-to-pdf.sh [docs/low-level-design.md]
set -euo pipefail

SRC="${1:-docs/low-level-design.md}"
NAME="$(basename "${SRC%.md}")"
OUT_DIR="build/docs"
mkdir -p "$OUT_DIR"

npx -y @mermaid-js/mermaid-cli@11.4.2 -i "$SRC" -o "$OUT_DIR/$NAME.md" -e svg -b white
npx -y md-to-pdf@5.2.4 "$OUT_DIR/$NAME.md" \
  --pdf-options '{"format": "A4", "margin": {"top": "18mm", "bottom": "18mm", "left": "14mm", "right": "14mm"}, "printBackground": true}' \
  --css 'body { font-size: 11px; } table { font-size: 10px; } pre, code { font-size: 9.5px; white-space: pre-wrap; } img { max-width: 100%; }'

echo "PDF written to $OUT_DIR/$NAME.pdf"
