param([ValidateSet('check','start','stop','status','run','once')][string]$Action = 'status')
$ErrorActionPreference = 'Stop'
$PortalWorkerRoot = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $PortalWorkerRoot
try {
    . "$PSScriptRoot/activar-herramientas.ps1"
    python -m marketing.portal_worker $Action
    exit $LASTEXITCODE
} finally { Pop-Location }
