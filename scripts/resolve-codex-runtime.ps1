# La tarea de Windows no hereda las variables del proceso de la app Codex.
# Resolver el paquete instalado evita caer silenciosamente en otra CLI del PATH.
function Resolve-InfiniteCodexAppRuntime {
    [CmdletBinding()]
    param([switch]$Required)

    if (-not (Get-Command Get-AppxPackage -ErrorAction SilentlyContinue)) {
        if ($Required) { throw 'No se puede consultar la instalación de Codex de este usuario.' }
        return $null
    }
    try {
        $registeredPackages = @(Get-AppxPackage -Name 'OpenAI.Codex' -ErrorAction Stop |
            Where-Object {
                $_.Name -eq 'OpenAI.Codex' -and
                $_.PackageFamilyName -eq 'OpenAI.Codex_2p2nqsd0c76g0'
            } | Sort-Object { [version]$_.Version } -Descending)
    } catch {
        if ($Required) { throw 'No se pudo verificar el paquete registrado de Codex.' }
        return $null
    }
    if ($registeredPackages.Count -eq 0) {
        if ($Required) { throw 'Falta la app Codex registrada y verificada para este usuario; el productor no se inició.' }
        return $null
    }

    # No bajar a una versión anterior si el paquete vigente tiene un problema.
    $registeredPackage = $registeredPackages[0]
    if ([string]$registeredPackage.Status -ne 'Ok' -or [string]$registeredPackage.SignatureKind -ne 'Store') {
        throw 'El paquete vigente de Codex no tiene estado o firma Store validos.'
    }
    if (-not [System.IO.Path]::IsPathRooted([string]$registeredPackage.InstallLocation)) {
        throw 'La ubicación registrada de Codex no es una ruta absoluta.'
    }
    $runtimeExecutable = Join-Path $registeredPackage.InstallLocation 'app\resources\codex.exe'
    if (-not (Test-Path -LiteralPath $runtimeExecutable -PathType Leaf)) {
        throw 'Falta la CLI incluida en la app Codex registrada; no se usó otra instalación.'
    }
    $signature = Get-AuthenticodeSignature -LiteralPath $runtimeExecutable -ErrorAction Stop
    if ([string]$signature.Status -ne 'Valid' -or
        [string]$signature.SignerCertificate.Subject -notmatch '^CN="?OpenAI OpCo, LLC"?(?:,|$)') {
        throw 'La CLI de la app Codex no tiene una firma válida de OpenAI; el productor no se inició.'
    }
    $resolvedExecutable = (Get-Item -LiteralPath $runtimeExecutable -ErrorAction Stop).FullName
    $env:CODEX_APP_RUNTIME_CLI_PATH = $resolvedExecutable
    # Son metadatos públicos de la instalación, nunca credenciales o configuración del usuario.
    return [pscustomobject]@{
        path = $resolvedExecutable
        packageVersion = [string]$registeredPackage.Version
        signature = [string]$signature.Status
    }
}
