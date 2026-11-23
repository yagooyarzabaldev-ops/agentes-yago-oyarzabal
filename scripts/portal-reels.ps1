param([Parameter(ValueFromRemainingArguments=$true)][string[]]$PortalArgs)
$ErrorActionPreference = 'Stop'
$PortalRoot = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $PortalRoot
try {
    . "$PSScriptRoot/activar-herramientas.ps1"
    python -m marketing.telemetry run --agent 00-orquestador --task "Conexión con pedidos de reels" -- python -m marketing.portal @PortalArgs
    exit $LASTEXITCODE
} finally { Pop-Location }
