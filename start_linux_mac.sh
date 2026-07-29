#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
  echo "Criando ambiente virtual..."
  python3 -m venv .venv
fi

source .venv/bin/activate

if [[ "$(uname -s)" == "Linux" ]] && ! command -v rsync >/dev/null 2>&1; then
  echo "Aviso: rsync não foi encontrado. A aplicação usará o modo portátil, mais lento."
  echo "No Linux Mint, instale com: sudo apt install rsync"
  echo
fi
if ! python -c "import flask" >/dev/null 2>&1; then
  echo "Instalando dependências..."
  python -m pip install -r requirements.txt
fi

python app.py
