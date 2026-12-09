#!/bin/sh
# Trust the extra certificate authorities in $1 (default /tmp/extra-ca): every *.crt and *.pem file there is added to
# the system store. For a network that replaces public certificates with its own. Run as root, after the step that
# installs ca-certificates. With no such file it adds nothing and leaves the store alone.
set -eu
from="${1:-/tmp/extra-ca}"
into=/usr/local/share/ca-certificates/airlock-extra
found=0
for file in "$from"/*.crt "$from"/*.pem; do
  [ -f "$file" ] || continue
  mkdir -p "$into"
  name=$(basename "$file")
  # update-ca-certificates reads only files ending in .crt.
  cp "$file" "$into/${name%.*}.crt"
  found=$((found + 1))
done
if [ "$found" -gt 0 ]; then
  update-ca-certificates
  echo "trusted $found extra certificate file(s)"
fi
rm -rf "$from"
