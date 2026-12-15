$ErrorActionPreference = 'Stop'
$entry = Join-Path $PSScriptRoot 'tools/build_builder.py'
$buildArgs = $args
foreach ($candidate in @($env:PYTHON, 'python3', 'python3.14', 'python3.13', 'python3.12', 'python', 'py')) {
    if (-not $candidate -or -not (Get-Command $candidate -ErrorAction SilentlyContinue)) {
        continue
    }
    $pythonArgs = @()
    if ($candidate -eq 'py') { $pythonArgs = @('-3') }
    try {
        & $candidate @pythonArgs -c 'import sys; sys.exit(sys.version_info < (3,12))' 2>$null
    } catch {
        continue
    }
    if ($LASTEXITCODE -eq 0) {
        & $candidate @pythonArgs -B $entry @buildArgs
        exit $LASTEXITCODE
    }
}
[Console]::Error.WriteLine('Python 3.12 or newer required')
exit 2
