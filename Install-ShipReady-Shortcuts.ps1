# V6 candidate: creates only new links when the owner intentionally runs it.
# No policy, registry, password-manager contents, existing installation or data is changed.
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$desktop = [Environment]::GetFolderPath('DesktopDirectory')
if (!(Test-Path -LiteralPath $desktop -PathType Container)) { throw 'Desktop directory unavailable.' }
$shell = New-Object -ComObject WScript.Shell
$spec = @(
    @{ Name = 'ShipReady V6 个人验收'; File = 'Start-ShipReady.cmd' },
    @{ Name = 'ShipReady 演示'; File = 'Start-ShipReady-Demo.cmd' }
)
# Validate every destination before changing anything; never overwrite old links.
foreach ($item in $spec) {
    $target = Join-Path $root $item.File
    $link = Join-Path $desktop ($item.Name + '.lnk')
    if (!(Test-Path -LiteralPath $target -PathType Leaf)) { throw 'Candidate launcher missing.' }
    if (Test-Path -LiteralPath $link) {
        $existing = $shell.CreateShortcut($link)
        if ($existing.TargetPath -ne $target -or $existing.Arguments) { throw 'A different desktop shortcut already exists; no links changed.' }
    }
}
foreach ($item in $spec) {
    $link = Join-Path $desktop ($item.Name + '.lnk')
    if (Test-Path -LiteralPath $link) { continue }
    $shortcut = $shell.CreateShortcut($link)
    $shortcut.TargetPath = Join-Path $root $item.File
    $shortcut.WorkingDirectory = $root
    $shortcut.Description = 'ShipReady V6 isolated candidate'
    $shortcut.Save()
}
Write-Host 'ShipReady candidate shortcuts ready. Existing links and user data were not changed.'
