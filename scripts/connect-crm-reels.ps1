param(
    [string]$CrmRoot = (Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) 'crm-ia'),
    [string]$ToolsRoot = 'D:/Herramientas/marketing/instagram-reference',
    [string]$VerifiedImageCommit = ''
)

$ErrorActionPreference = 'Stop'
$ContentRepository = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $ContentRepository
try {
    . "$PSScriptRoot/activar-herramientas.ps1"
    $setupArguments = @('-m', 'marketing.crm_setup', '--crm-root', $CrmRoot, '--tools-root', $ToolsRoot)
    if ($VerifiedImageCommit) { $setupArguments += @('--verified-image-commit', $VerifiedImageCommit) }
    python @setupArguments
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
