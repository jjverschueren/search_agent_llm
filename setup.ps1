param([switch]$Check)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPython)) {
    $candidatePythons = @(
        (Get-Command python -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source),
        (Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe')
    )
    $selectedPython = $null
    foreach ($candidatePython in $candidatePythons) {
        if ($candidatePython -and (Test-Path -LiteralPath $candidatePython)) {
            & $candidatePython -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)'
            if ($LASTEXITCODE -eq 0) { $selectedPython = $candidatePython; break }
        }
    }
    if (-not $selectedPython) { throw 'Instala Python 3.11 o superior y vuelve a ejecutar.' }
    & $selectedPython -m venv .venv
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
# Re-register the editable source after copying or moving the repository.
& $venvPython -m pip install -e '.[dev]' -c requirements.lock
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
if ($Check) {
    foreach ($arguments in @(
        @('-m','pytest'), @('-m','ruff','check','.'),
        @('-m','ruff','format','--check','.'), @('-m','mypy'),
        @('scripts/check_secrets.py'), @('-m','evidence_first.cli','demo')
    )) {
        & $venvPython @arguments
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
}
