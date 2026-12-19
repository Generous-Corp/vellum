@echo off
setlocal DisableDelayedExpansion
set "PYTHONDONTWRITEBYTECODE=1"

python3.exe -I -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 (
    set "vellum_python=python3.exe"
    goto run
)
python.exe -I -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 (
    set "vellum_python=python.exe"
    goto run
)
>&2 echo vellum requires Python 3.9 or newer ^(python3 or python on PATH^).
exit /b 127

:run
%vellum_python% -I -c "from pathlib import Path; import subprocess, sys; cli = Path(sys.argv[1]).resolve().parents[2] / 'vellum_cli.py'; sys.exit(subprocess.call([sys.executable, str(cli), *sys.argv[2:]]))" "%~f0" %*
exit /b %errorlevel%
