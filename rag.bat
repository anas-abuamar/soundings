@echo off
rem Command line on Windows:  rag ask <collection> "question"   (rag --help lists everything).
rem Run start.bat once first so .venv\ exists.
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Run start.bat once first.
  exit /b 1
)
set "PYTHONPATH=%~dp0"
"%~dp0.venv\Scripts\python.exe" -m localrag %*
