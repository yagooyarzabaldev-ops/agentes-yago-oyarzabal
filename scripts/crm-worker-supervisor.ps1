param([switch]$Once)
$ErrorActionPreference = 'Stop'
$contentRoot = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $contentRoot
try {
    . "$PSScriptRoot/activar-herramientas.ps1"
    $runtimePath = Join-Path $contentRoot 'runtime/crm-content'
    New-Item -ItemType Directory -Force -Path $runtimePath | Out-Null
    do {
        # start es idempotente: identifica PID + fecha de creación y conserva el lock.
        # Pausa persistente de mantenimiento para que stop no sea revertido por el supervisor.
        if (-not (Test-Path -LiteralPath (Join-Path $runtimePath 'supervisor.paused'))) {
            python -m marketing.crm_worker start *> (Join-Path $runtimePath 'supervisor-last.log')
        }
        if ($Once) { break }
        Start-Sleep -Seconds 60
    } while ($true)
} finally { Pop-Location }
