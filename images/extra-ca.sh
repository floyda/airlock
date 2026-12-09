#!/bin/sh
# Trust the extra certificate authorities in $1 (default /tmp/extra-ca): every *.crt and *.pem file there that holds
# a certificate in PEM form is added to the system store, under its own full name. For a network that replaces public
# certificates with its own. Run as root, after the step that installs ca-certificates. With no such file it adds
# nothing and leaves the store alone. A file holding a private key stops the build before anything is added.
# It only reads $1: in the build that folder is a read-only mount.
set -eu
from="${1:-/tmp/extra-ca}"
into=/usr/local/share/ca-certificates/airlock-extra
for file in "$from"/* "$from"/.[!.]*; do
  [ -f "$file" ] || continue
  if grep -q "PRIVATE KEY" "$file"; then
    echo "$(basename "$file"): holds a private key; images/extra-ca/ wants a certificate authority's certificate, not its key" >&2
    exit 1
  fi
done
found=0
for file in "$from"/* "$from"/.[!.]*; do
  [ -f "$file" ] || continue
  name=$(basename "$file")
  [ "$name" = .gitkeep ] && continue
  case "$name" in
    *.crt|*.pem) grep -q -- "-----BEGIN CERTIFICATE-----" "$file" && taken=yes || taken=no ;;
    *) taken=no ;;
  esac
  if [ "$taken" = no ]; then
    echo "$name: not taken; only *.crt and *.pem files holding a certificate in PEM form are read" >&2
    continue
  fi
  mkdir -p "$into"
  # update-ca-certificates reads only files ending in .crt; the full name is kept, so a.crt and a.pem stay apart.
  case "$name" in
    *.crt) cp "$file" "$into/$name" ;;
    *) cp "$file" "$into/$name.crt" ;;
  esac
  found=$((found + 1))
done
if [ "$found" -gt 0 ]; then
  update-ca-certificates
  echo "trusted $found extra certificate file(s)"
fi
