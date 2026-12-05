# Build dist\Nudge\ with Nudge.exe and nudge-cli.exe. Run from the repo root in PowerShell.
$ErrorActionPreference = "Stop"
py -3 -m venv .venv-win
.\.venv-win\Scripts\pip install -e . pyinstaller
.\.venv-win\Scripts\python packaging\windows\make_ico.py
.\.venv-win\Scripts\pyinstaller --noconfirm packaging\windows\nudge.spec
Write-Host "Built dist\Nudge\Nudge.exe"
