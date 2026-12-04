#!/bin/sh
# Builds the product into out/.
set -eu
rm -rf out
mkdir -p out/bin
cp src/convert.py out/bin/convert
chmod +x out/bin/convert
