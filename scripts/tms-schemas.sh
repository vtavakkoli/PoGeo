#!/bin/sh
# Fetch the official JSON schemas used by the Annex A tests.
set -eu
mkdir -p reports/tms
while read -r checksum schema; do
    curl -fsS --retry 3 "https://schemas.opengis.net/tms/2.0/json/$schema" -o "reports/tms/$schema"
    echo "$checksum  reports/tms/$schema" | sha256sum -c -
done < scripts/tms.sha256
