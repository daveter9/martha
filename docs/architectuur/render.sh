#!/usr/bin/env bash
# Renders the C4 diagrams (*.puml) in this folder to SVG, next to their source.
#   bash docs/architectuur/render.sh
# Needs only Java (sudo apt install default-jre-headless). PlantUML (MIT build) contains the C4
# library and the layout engine, so no Graphviz and no internet, except for the first run: that
# downloads the jar once to ~/.cache/martha. Without internet: PLANTUML_JAR=/path/to/plantuml.jar
set -euo pipefail

VERSION=1.2026.10
SHA256=b0387a5d8edf062a288017fa1b52aa1774ae6f7e90705194eaecff5ab8b80662
URL=https://repo1.maven.org/maven2/net/sourceforge/plantuml/plantuml-mit
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/martha"

cd "$(dirname "${BASH_SOURCE[0]}")"
command -v java >/dev/null || { echo "ERROR: Java is missing: sudo apt install default-jre-headless" >&2; exit 1; }
jar="${PLANTUML_JAR:-$CACHE/plantuml-mit-$VERSION.jar}"
if [ -z "${PLANTUML_JAR:-}" ] && [ ! -f "$jar" ]; then
    mkdir -p "$CACHE"
    curl -fsSL --retry 5 --retry-delay 10 "$URL/$VERSION/plantuml-mit-$VERSION.jar" -o "$jar.part"
    echo "$SHA256  $jar.part" | sha256sum -c --quiet || { echo "ERROR: wrong checksum: $jar.part" >&2; exit 1; }
    mv "$jar.part" "$jar"
fi
java -Djava.awt.headless=true -jar "$jar" -failfast2 -tsvg ./*.puml
ls -- *.svg
