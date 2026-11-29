"""Windows startup selection using mocked package/signature records, never a model call."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHELL = shutil.which('powershell.exe')
HELPER = ROOT / 'scripts/resolve-codex-runtime.ps1'


@unittest.skipUnless(os.name == 'nt' and SHELL, 'Windows PowerShell startup contract')
class CodexRuntimeSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def package(self, name, version, *, family='OpenAI.Codex_2p2nqsd0c76g0', status='Ok', signature='Store', exists=True):
        directory = self.root / name
        binary = directory / 'app/resources/codex.exe'
        if exists:
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b'Offline executable fixture. Never executed.')
        return {'Name': 'OpenAI.Codex', 'Version': version, 'PackageFamilyName': family,
                'Status': status, 'SignatureKind': signature, 'InstallLocation': str(directory)}

    def resolve(self, packages, *, signature='Valid', signer='CN="OpenAI OpCo, LLC", O="OpenAI OpCo, LLC", C=US', required=True):
        settings = self.root / 'fixture.json'
        settings.write_text(json.dumps({'packages': packages, 'signature': signature, 'signer': signer,
                                        'required': required}), encoding='utf-8')
        def literal(path):
            return "'" + str(path).replace("'", "''") + "'"
        script = self.root / 'check.ps1'
        script.write_text("""$ErrorActionPreference = 'Stop'
$fixture = Get-Content -LiteralPath SETTINGS -Raw | ConvertFrom-Json
function Get-AppxPackage {
    [CmdletBinding()] param([string]$Name)
    return $fixture.packages
}
function Get-AuthenticodeSignature {
    [CmdletBinding()] param([string]$LiteralPath)
    return [pscustomobject]@{ Status = $fixture.signature; SignerCertificate = [pscustomobject]@{ Subject = $fixture.signer } }
}
$env:CODEX_APP_RUNTIME_CLI_PATH = 'stale-npm-runtime.exe'
. HELPER
try {
    $result = Resolve-InfiniteCodexAppRuntime -Required:$fixture.required
    [pscustomobject]@{ ok = $true; result = $result; selected = $env:CODEX_APP_RUNTIME_CLI_PATH } | ConvertTo-Json -Compress -Depth 6
} catch {
    [pscustomobject]@{ ok = $false; message = $_.Exception.Message; selected = $env:CODEX_APP_RUNTIME_CLI_PATH } | ConvertTo-Json -Compress
}
""".replace('SETTINGS', literal(settings)).replace('HELPER', literal(HELPER)), encoding='utf-8-sig')
        result = subprocess.run([SHELL, '-NoProfile', '-NonInteractive', '-File', str(script)],
                                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_selects_newest_registered_signed_app_over_stale_inherited_npm(self):
        old = self.package('old', '26.1110.1.0')
        latest = self.package('latest', '26.1120.6357.0')
        result = self.resolve([old, latest])
        self.assertTrue(result['ok'])
        self.assertEqual(result['result']['packageVersion'], latest['Version'])
        self.assertEqual(Path(result['selected']), Path(latest['InstallLocation']) / 'app/resources/codex.exe')

    def test_invalid_signature_or_wrong_signer_blocks_selection(self):
        package = self.package('app', '26.1120.1.0')
        for status, signer in [('NotSigned', 'CN="OpenAI OpCo, LLC"'), ('Valid', 'CN="Other Publisher, LLC"')]:
            with self.subTest(status=status, signer=signer):
                result = self.resolve([package], signature=status, signer=signer)
                self.assertFalse(result['ok'])
                self.assertEqual(result['selected'], 'stale-npm-runtime.exe')

    def test_missing_newest_binary_does_not_silently_downgrade(self):
        old = self.package('old', '26.1110.1.0')
        latest = self.package('latest', '26.1120.1.0', exists=False)
        result = self.resolve([old, latest])
        self.assertFalse(result['ok'])
        self.assertEqual(result['selected'], 'stale-npm-runtime.exe')

    def test_absent_or_foreign_registration_is_required_for_supervisor(self):
        for packages in ([], [self.package('foreign', '99.0.0.0', family='Other.Codex_unknown')]):
            with self.subTest(packages=packages):
                result = self.resolve(packages)
                self.assertFalse(result['ok'])
        optional = self.resolve([], required=False)
        self.assertTrue(optional['ok'])
        self.assertIsNone(optional['result'])

    def test_invalid_latest_package_does_not_select_an_older_installation(self):
        old = self.package('old-valid', '26.1110.1.0')
        latest = self.package('latest-invalid', '26.1120.1.0', signature='None')
        result = self.resolve([old, latest])
        self.assertFalse(result['ok'])
        self.assertEqual(result['selected'], 'stale-npm-runtime.exe')


if __name__ == '__main__':
    unittest.main()
