#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
input=$(mktemp)
trap 'rm -f "$input"' EXIT
printf '@tailwind base;\n@tailwind components;\n@tailwind utilities;\n' > "$input"
npm exec --yes --package=tailwindcss@3.4.17 -- tailwindcss -i "$input" -o static/parent.min.css --content ./templates/parent_portal.html --minify
