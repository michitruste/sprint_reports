#!/usr/bin/env bash
# Crea el entorno la primera vez, instala dependencias y abre la app en la red.
cd "$(dirname "$0")/.."
if [ ! -d .venv ]; then
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
fi
.venv/bin/pip install -q -r requirements.txt   # instala lo que falte
[ -f .env ] || cp .env.example .env
echo "Abre: http://localhost:8501  (desde la red: http://$(hostname -I 2>/dev/null | awk '{print $1}'):8501)"
.venv/bin/python -m streamlit run app.py --server.address 0.0.0.0 --server.port 8501 --browser.gatherUsageStats false
