#!/usr/bin/env bash
# Creates the environment the first time, installs dependencies and opens the app on the network.
cd "$(dirname "$0")/.."
if [ ! -d .venv ]; then
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
fi
.venv/bin/pip install -q -r requirements.txt   # installs anything missing
[ -f .env ] || cp .env.example .env
echo "Open: http://localhost:8501  (from the network: http://$(hostname -I 2>/dev/null | awk '{print $1}'):8501)"
.venv/bin/python -m streamlit run app.py --server.address 0.0.0.0 --server.port 8501 --browser.gatherUsageStats false
