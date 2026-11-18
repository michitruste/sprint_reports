@echo off
REM Double click: creates the environment the first time, installs dependencies and opens the app on the network.
cd /d "%~dp0.."
if not exist .venv (
    echo Creating virtual environment...
    python -m venv .venv
    .venv\Scripts\python -m pip install --upgrade pip
)
REM Always install anything missing from requirements.txt (fast if everything is already there)
.venv\Scripts\python -m pip install -q -r requirements.txt
if not exist .env copy .env.example .env >nul
echo.
echo Open on this computer:          http://localhost:8501
echo From another computer on the LAN: http://%COMPUTERNAME%:8501  (or this computer's IP)
echo.
.venv\Scripts\python -m streamlit run app.py --server.address 0.0.0.0 --server.port 8501 --browser.gatherUsageStats false
pause
