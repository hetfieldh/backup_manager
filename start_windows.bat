@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (
  set "PYTHON_CMD=py"
) else (
  set "PYTHON_CMD=python"
)

if not exist .venv (
  echo Criando ambiente virtual...
  %PYTHON_CMD% -m venv .venv || goto :error
)

call .venv\Scripts\activate || goto :error
python -c "import flask" >nul 2>nul
if errorlevel 1 (
  echo Instalando dependencias...
  python -m pip install -r requirements.txt || goto :error
)

python app.py
goto :end

:error
echo.
echo Nao foi possivel iniciar o Backup.
pause

:end
endlocal
