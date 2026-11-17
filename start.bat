@echo off
rem Local RAG: double-click to start on Windows.
rem The first run sets up Python 3.12 and four small packages inside this folder (.venv\, and .uv\ if you do not
rem already have uv, a Python manager). Then it opens the app in your browser. Close this window to stop the app.
setlocal
cd /d "%~dp0"
set "HERE=%CD%"
where uv >nul 2>nul
if %errorlevel%==0 (
  set "UV=uv"
) else (
  set "UV_INSTALL_DIR=%HERE%\.uv\bin"
  set "UV_NO_MODIFY_PATH=1"
  set "UV_PYTHON_INSTALL_DIR=%HERE%\.uv\python"
  set "UV_CACHE_DIR=%HERE%\.uv\cache"
  set "UV=%HERE%\.uv\bin\uv.exe"
)
if not exist "%UV%" if not "%UV%"=="uv" (
  echo Getting uv, a small Python manager ^(kept in .uv\^) ...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/0.13.5/install.ps1 | iex" || goto :fail
)
echo Checking Python and packages ^(the first time takes a minute or two^) ...
"%UV%" sync --frozen --no-dev --quiet || goto :fail
where ollama >nul 2>nul || echo   Ollama is not installed yet. Get it free from https://ollama.com/download, open it once, then start again.
".venv\Scripts\python.exe" -m localrag serve %*
exit /b 0
:fail
echo.
echo Setup stopped; see the messages above.
pause
exit /b 1
