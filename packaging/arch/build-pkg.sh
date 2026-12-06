#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
makepkg -f --clean
echo "Pacote Arch/CachyOS gerado em: $(pwd)"
ls -lh ./*.pkg.tar.*
