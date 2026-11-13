@echo off
REM Doble clic: crea el entorno la primera vez, instala dependencias y abre la app en la red.
cd /d "%~dp0.."
if not exist .venv (
    echo Creando entorno virtual...
    python -m venv .venv
    .venv\Scripts\python -m pip install --upgrade pip
)
REM Siempre instala lo que falte de requirements.txt (rápido si ya está todo)
.venv\Scripts\python -m pip install -q -r requirements.txt
if not exist .env copy .env.example .env >nul
echo.
echo Abre en esta compu:      http://localhost:8501
echo Desde otra compu de la red: http://%COMPUTERNAME%:8501  (o la IP de esta compu)
echo.
.venv\Scripts\python -m streamlit run app.py --server.address 0.0.0.0 --server.port 8501 --browser.gatherUsageStats false
pause
