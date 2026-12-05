# Build dist\Nudge\ with Nudge.exe and nudge-cli.exe. Run from the repo root in PowerShell.
$ErrorActionPreference = "Stop"

# $ErrorActionPreference doesn't cover native programs: check each exit code.
function Run {
    & $args[0] $args[1..($args.Count - 1)]
    if ($LASTEXITCODE -ne 0) { throw "Failed ($LASTEXITCODE): $($args -join ' ')" }
}

Run py -3 -m venv .venv-win
Run .\.venv-win\Scripts\python -m pip install . pyinstaller
Run .\.venv-win\Scripts\python packaging\windows\make_ico.py
Run .\.venv-win\Scripts\pyinstaller --noconfirm packaging\windows\nudge.spec
Write-Host "Built dist\Nudge\Nudge.exe"
