param([ValidateSet('check','start','stop','status','run','once')][string]$Action = 'status')
$ErrorActionPreference = 'Stop'
$CrmWorkerRoot = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $CrmWorkerRoot
try {
    . "$PSScriptRoot/activar-herramientas.ps1"
    python -m marketing.crm_worker $Action
    exit $LASTEXITCODE
} finally { Pop-Location }
