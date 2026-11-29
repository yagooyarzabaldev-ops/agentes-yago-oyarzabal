param(
    [string]$CrmRoot = (Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) 'crm-ia'),
    [string]$ToolsRoot = 'D:/Herramientas/marketing/instagram-reference'
)

$ErrorActionPreference = 'Stop'
$ContentRepository = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $ContentRepository
try {
    . "$PSScriptRoot/activar-herramientas.ps1"
    python -m marketing.crm_setup --crm-root $CrmRoot --tools-root $ToolsRoot
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
