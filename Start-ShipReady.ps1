# Local-only launcher discovery. Never changes the user's PATH, registry,
# execution policy, installed programs or existing ShipReady data.
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$forward = @()
$personalTrial = $false
$personalMode = $false
$verifySol = $false
$explicit = $env:SHIPREADY_PYTHON
for ($i=0; $i -lt $args.Count; $i++) {
    if ($args[$i] -eq '--personal') {
        $personalMode = $true
    } elseif ($args[$i] -eq '--verify-sol') {
        $verifySol = $true
    } elseif ($args[$i] -eq '--personal-trial') {
        $personalTrial = $true
    } elseif ($args[$i] -eq '--python') {
        if ($i+1 -ge $args.Count) { Write-Host 'Missing absolute Python path after --python.' -ForegroundColor Red; exit 1 }
        $i++; $explicit = $args[$i]
    } else { $forward += $args[$i] }
}
if ($forward -contains '--help' -or $forward -contains '-h') {
    Write-Host 'ShipReady: --setup-only (prepare once online), --demo (default no-login), --personal (protected personal workbench), --no-open, --port N, --rebuild, --python "absolute Python 3.12 executable"'
    Write-Host 'Double-click Prepare-ShipReady.cmd once, then Start-ShipReady.cmd (demo) or Start-ShipReady-Personal.cmd. Set SHIPREADY_PYTHON to choose a verified Python 3.12 explicitly.'
    Write-Host '普通启动默认免登录独立演示；个人入口仍检查已有 Codex ChatGPT 登录。SHIPREADY_ENABLE_SOL=0 禁用；--verify-sol 先检查状态并预览合成测试，再询问是否发送。--personal-trial 仅显式打开原试用数据。'
    exit 0
}
# Normal public entry is the no-login, synthetic demo. A real personal store
# must be selected explicitly; never infer consent from a browser or stale data.
if (($personalMode -or $personalTrial) -and $forward -contains '--demo') { Write-Host 'Personal and demo are separate modes.' -ForegroundColor Red; exit 1 }
if (!$personalMode -and !$personalTrial -and !$verifySol -and $forward -notcontains '--demo' -and $forward -notcontains '--setup-only' -and $forward -notcontains '--rebuild' -and !($forward -like '--internal-*')) { $forward += '--demo' }
$venv = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$systemPath = @((Join-Path $env:SystemRoot 'System32'), $env:SystemRoot)
$ordinaryPath = @($env:Path -split ';' | Where-Object {
    $_ -and $_ -match '^[A-Za-z]:\\' -and $_ -notmatch '(?i)(^|[\\/])(anaconda[^\\/]*|miniconda[^\\/]*|miniforge[^\\/]*|mambaforge[^\\/]*|conda|WindowsApps)([\\/]|$)'
})
# Keep only genuine local, fixed directories; never preserve the project
# directory, a UNC location, a drive-relative path or a linked directory in
# PATH for subsequent Node/npm/venv management.
$ordinaryPath = @($ordinaryPath | Where-Object {
    try {
        $dir = Get-Item -LiteralPath $_ -Force
        if (!$dir.PSIsContainer -or $dir.FullName -eq $PSScriptRoot -or
            $dir.FullName.StartsWith(($PSScriptRoot.TrimEnd('\') + '\'),[StringComparison]::OrdinalIgnoreCase)) { return $false }
        if ($env:CONDA_PREFIX -and ($dir.FullName -eq $env:CONDA_PREFIX -or
            $dir.FullName.StartsWith(($env:CONDA_PREFIX.TrimEnd('\') + '\'),[StringComparison]::OrdinalIgnoreCase))) { return $false }
        if (([IO.DriveInfo]::new([IO.Path]::GetPathRoot($dir.FullName))).DriveType -ne [IO.DriveType]::Fixed) { return $false }
        while ($dir) {
            if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
            $dir=$dir.Parent
        }
        return $true
    } catch { return $false }
})
# Drop active python/conda overrides only for this process and its children.
foreach ($name in @((Get-ChildItem Env: | Where-Object { $_.Name -match '^(?i:PYTHONHOME|PYTHONPATH|PYTHONSTARTUP|PYTHONUSERBASE|PYTHONEXECUTABLE|VIRTUAL_ENV|CONDA_.*)$' }).Name)) {
    if ($name) { Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue }
}
function Get-LocalExecutable([string]$candidate) {
    try {
        if (!$candidate -or $candidate.Contains('"') -or $candidate.Contains([char]0) -or $candidate -notmatch '^[A-Za-z]:\\' -or $candidate -match '(?i)[\\/]WindowsApps[\\/]') { return $null }
        $item = Get-Item -LiteralPath $candidate -Force
        if ($item.PSIsContainer -or $item.Extension -ne '.exe') { return $null }
        if (([IO.DriveInfo]::new([IO.Path]::GetPathRoot($item.FullName))).DriveType -ne [IO.DriveType]::Fixed) { return $null }
        $cursor = $item
        while ($cursor) {
            if ($cursor.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $null }
            if ($cursor -is [IO.FileInfo]) { $cursor = $cursor.Directory } else { $cursor = $cursor.Parent }
        }
        return $item.FullName
    } catch { return $null }
}
function Test-Python([string]$candidate, [bool]$allowLocalVenv=$false) {
    $full = Get-LocalExecutable $candidate
    if (!$full) { return $null }
    # Never auto-execute a project-supplied python.exe or borrow a sibling QA
    # venv. The only executable allowed inside this checkout is its own venv.
    if ($full.StartsWith(($PSScriptRoot.TrimEnd('\') + '\'),[StringComparison]::OrdinalIgnoreCase) -and
        (!$allowLocalVenv -or $full -ne $venv)) { return $null }
    $proc = $null
    try {
        $psi = New-Object Diagnostics.ProcessStartInfo
        $psi.FileName = $full
        # -I ignores caller environment; stdlib module imports catch incomplete
        # installers and wrong-DLL/Anaconda2.7 cases before any project code.
        $psi.Arguments = '-I -c "import sys,json,ssl,sqlite3,venv,ensurepip; print(json.dumps(dict(version=list(sys.version_info[:2]),prefix=sys.prefix,base=sys.base_prefix,executable=sys.executable)))"'
        $psi.WorkingDirectory = (Join-Path $env:SystemRoot "System32")
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.EnvironmentVariables['PATH'] = (@((Split-Path -Parent $full)) + $systemPath) -join ';'
        $proc = [Diagnostics.Process]::Start($psi)
        $out = $proc.StandardOutput.ReadToEndAsync()
        $err = $proc.StandardError.ReadToEndAsync()
        if (!$proc.WaitForExit(15000)) { $proc.Kill(); return $null }
        if ($proc.ExitCode -ne 0) { return $null }
        $proof = $out.GetAwaiter().GetResult() | ConvertFrom-Json
        if ($proof.version[0] -ne 3 -or $proof.version[1] -ne 12 -or $proof.executable -ne $full) { return $null }
        if ($proof.prefix -ne $proof.base) {
            if (!$allowLocalVenv -or $proof.prefix -ne (Join-Path $PSScriptRoot '.venv')) { return $null }
        }
        return $full
    } catch { return $null }
    finally { if ($proc) { $proc.Dispose() } }
}
function Find-ShipReadyCodex {
    # No cwd, imported project, user-supplied PATH or network search. A
    # standalone CLI may be explicitly configured by its absolute path.
    if ($env:SHIPREADY_CODEX_EXE) {
        $candidate = $env:SHIPREADY_CODEX_EXE
    } else {
        $candidate = $null
        try {
            $pkg = Get-AppxPackage -Name OpenAI.Codex -ErrorAction Stop |
                Where-Object { $_.PackageFamilyName -eq 'OpenAI.Codex_2p2nqsd0c76g0' } |
                Select-Object -First 1
            if ($pkg) { $candidate = Join-Path $pkg.InstallLocation 'app\resources\codex.exe' }
        } catch {}
        if (!$candidate -and $env:CODEX_ELECTRON_RESOURCES_PATH) {
            $candidate = Join-Path $env:CODEX_ELECTRON_RESOURCES_PATH 'codex.exe'
            $apps = Join-Path $env:ProgramFiles 'WindowsApps'
            if ($candidate -notmatch ('^' + [regex]::Escape($apps) + '\\OpenAI\.Codex_[\w.]+__2p2nqsd0c76g0\\app\\resources\\codex\.exe$')) {
                $candidate = $null
            }
        }
        if (!$candidate) {
            # A normal Explorer session has no Electron variables. On restricted
            # desktops AppX enumeration may also be unavailable. Use only the
            # registered package *name*, never a user-registry command or path.
            try {
            $packages = Get-Item -LiteralPath 'HKCU:\Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages'
            $versions = $packages.GetSubKeyNames() |
                Where-Object { $_ -match '^OpenAI\.Codex_\d+\.\d+\.\d+\.\d+_(x64|arm64)__2p2nqsd0c76g0$' } |
                Sort-Object { [version]($_.Split('_')[1]) } -Descending
            foreach ($package in $versions) {
                $installed = Join-Path $env:ProgramFiles "WindowsApps\$package\app\resources\codex.exe"
                if (Test-Path -LiteralPath $installed -PathType Leaf) { $candidate = $installed; break }
            }
            } catch {}
        }
    }
    # The registered MSIX Codex path is permitted here (not by generic
    # Python discovery). Explicit standalone CLI paths remain local only.
    if (!$candidate -or $candidate -notmatch '^[A-Za-z]:\\.+\\codex\.exe$') { return $null }
    try {
        $file = Get-Item -LiteralPath $candidate -Force -ErrorAction Stop
        if ($file.PSIsContainer -or
            $file.FullName.StartsWith(($PSScriptRoot.TrimEnd('\') + '\'),[StringComparison]::OrdinalIgnoreCase) -or
            ([IO.DriveInfo]::new([IO.Path]::GetPathRoot($file.FullName))).DriveType -ne [IO.DriveType]::Fixed) { return $null }
        $cursor = $file
        while ($cursor) {
            if ($cursor.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $null }
            if ($cursor -is [IO.FileInfo]) { $cursor=$cursor.Directory } else { $cursor=$cursor.Parent }
        }
        return $file.FullName
    } catch { return $null }
}
function Enable-ShipReadyDefaultSol {
    # Neither startup status nor a saved project preference authorizes data
    # transfer. Preserve every explicit provider/opt-out; no auth file read.
    $explicitEnabled = $null -ne $env:SHIPREADY_ENABLE_SOL
    if ($explicitEnabled -and $env:SHIPREADY_ENABLE_SOL -ne '1') {
        $env:SHIPREADY_SOL_DISCOVERY_STATE='EXPLICIT_DISABLED'; return
    }
    if ($env:SHIPREADY_MODEL_MODE -in @('off','offline','local','qwen','api') -or
        (($env:SHIPREADY_MODEL_MODE -ne 'sol') -and ($env:SHIPREADY_QWEN_ENABLED -eq '1' -or
          $env:SHIPREADY_API_ENABLED -eq '1' -or $env:SHIPREADY_LIVE_ENABLED -eq '1')) -or $env:SHIPREADY_V6_MODE -eq 'demo') {
        $env:SHIPREADY_SOL_DISCOVERY_STATE='EXPLICIT_OTHER_MODE'; return
    }
    if ($explicitEnabled -and $env:SHIPREADY_CODEX_EXE) {
        # An operator chose this path explicitly: do not replace it or change
        # their enable value. A consented dispatch still performs its guards.
        $env:SHIPREADY_SOL_DISCOVERY_STATE='EXPLICIT_CONFIGURED'; return
    }
    $proc = $null
    try {
        $dotEnv = Join-Path $PSScriptRoot '.env'
        # Key-name existence checks only; never print or export dotenv values.
        if ((Test-Path -LiteralPath $dotEnv -PathType Leaf) -and
            (Select-String -LiteralPath $dotEnv -Quiet -Pattern '^\s*(?:export\s+)?(?:SHIPREADY_ENABLE_SOL|SHIPREADY_CODEX_EXE|SHIPREADY_MODEL_MODE)\s*=|^\s*(?:export\s+)?(?:SHIPREADY_QWEN_ENABLED|SHIPREADY_API_ENABLED|SHIPREADY_LIVE_ENABLED)\s*=\s*["'']?1(?:["'']?\s*(?:#.*)?$)')) {
            $env:SHIPREADY_SOL_DISCOVERY_STATE='DEFERRED_EXPLICIT_ENV'; return
        }
        $cli = Find-ShipReadyCodex
        if (!$cli) { throw 'CLI missing' }
        $psi = New-Object Diagnostics.ProcessStartInfo
        $psi.FileName = $cli
        $psi.Arguments = 'login status'
        $psi.WorkingDirectory = Join-Path $env:SystemRoot 'System32'
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        # Use only the platform's CLI login context and OS necessities; do
        # not forward generic API keys, model secrets or project configuration.
        $psi.EnvironmentVariables.Clear()
        foreach ($key in @('SYSTEMROOT','WINDIR','USERPROFILE','HOME','APPDATA','LOCALAPPDATA','TEMP','TMP','CODEX_HOME','LANG','PROGRAMFILES','PATHEXT')) {
            $value=[Environment]::GetEnvironmentVariable($key,'Process')
            if ($null -ne $value) { $psi.EnvironmentVariables[$key]=$value }
        }
        $psi.EnvironmentVariables['PATH']=(@((Split-Path -Parent $cli),(Join-Path $env:SystemRoot 'System32'),$env:SystemRoot) -join ';')
        $proc = [Diagnostics.Process]::Start($psi)
        $out = $proc.StandardOutput.ReadToEndAsync()
        $err = $proc.StandardError.ReadToEndAsync()
        if (!$proc.WaitForExit(4000)) { $proc.Kill(); throw 'CLI timeout' }
        $observed=$out.GetAwaiter().GetResult() + [Environment]::NewLine + $err.GetAwaiter().GetResult()
        if ($proc.ExitCode -ne 0 -or $observed.Length -gt 65536 -or $observed -notmatch '(?im)^\s*Logged in using ChatGPT\.?\s*$') {
            $env:SHIPREADY_SOL_DISCOVERY_STATE='NOT_SIGNED_IN'; throw 'Login not verified'
        }
        $env:SHIPREADY_CODEX_EXE = $cli
        if (!$explicitEnabled) { $env:SHIPREADY_ENABLE_SOL = '1' }
        $env:SHIPREADY_SOL_DISCOVERY_STATE='CHATGPT_SIGNED_IN'
        Write-Host '[ShipReady] 已观察到本机 Codex ChatGPT 登录。尚未试连模型，也未发送任何项目内容。'
    } catch {
        if (!$explicitEnabled) { $env:SHIPREADY_ENABLE_SOL = '0' }
        if ($env:SHIPREADY_SOL_DISCOVERY_STATE -ne 'NOT_SIGNED_IN') { $env:SHIPREADY_SOL_DISCOVERY_STATE='UNAVAILABLE' }
        Write-Host '[ShipReady] SOL 暂不可用，仍可查看本地静态分析。需要时请登录 Codex 并重新打开工作台。' -ForegroundColor Yellow
    } finally {
        if ($proc) { $proc.Dispose() }
    }
}

$python = $null
try {
    if ($personalTrial) {
        if ($forward -contains '--demo' -or $forward -contains '--setup-only') { throw 'Use --personal-trial for personal review only.' }
        $trial = Join-Path $env:USERPROFILE 'ShipReady_V6_RC1_20261228\PersonalTrial'
        if (!(Test-Path -LiteralPath (Join-Path $trial 'v6-auth.sqlite3') -PathType Leaf) -or
            ((Get-Item -LiteralPath $trial).Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            ((Get-Item -LiteralPath (Split-Path -Parent $trial)).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'No existing RC1 PersonalTrial store was found. No new account or data was created.'
        }
        $env:SHIPREADY_DATA_DIR = $trial
        Write-Host '[ShipReady] Using your previous PersonalTrial account and projects.'
    }
    if ($explicit) {
        $python = Test-Python $explicit ($explicit -eq $venv)
        if (!$python) { throw 'Selected SHIPREADY_PYTHON/--python is not a healthy local Python 3.12 executable. Choose an installed base interpreter, not a QA or copied environment.' }
    } else {
        # Prefer only this candidate's own environment. Broken candidates are
        # never silently deleted or reused; Python launcher reports repair.
        if (Test-Path -LiteralPath $venv) { $python = Test-Python $venv $true }
        $candidates = @()
        foreach ($hive in @('CurrentUser','LocalMachine')) {
            foreach ($view in @('Registry64','Registry32')) {
                $baseKey = $null; $core = $null
                try {
                    $baseKey = [Microsoft.Win32.RegistryKey]::OpenBaseKey($hive,$view)
                    $core = $baseKey.OpenSubKey('Software\Python\PythonCore')
                    if (!$core) { continue }
                    foreach ($tag in $core.GetSubKeyNames() | Where-Object { $_ -match '^3\.12(?:-|$)' }) {
                        $install = $core.OpenSubKey($tag + '\InstallPath')
                        if (!$install) { continue }
                        try {
                            $exe = $install.GetValue('ExecutablePath')
                            if (!$exe -and $install.GetValue('')) { $exe = Join-Path ($install.GetValue('')) 'python.exe' }
                            if ($exe) { $candidates += [string]$exe }
                        } finally { $install.Dispose() }
                    }
                } catch {} finally { if ($core) { $core.Dispose() }; if ($baseKey) { $baseKey.Dispose() } }
            }
        }
        # Standard installer locations plus explicitly provided legacy PYTHON
        # and PATH entries. No recursive scan, App Execution Alias or cwd search.
        if ($env:LOCALAPPDATA) { $candidates += (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe') }
        if ($env:ProgramFiles) { $candidates += (Join-Path $env:ProgramFiles 'Python312\python.exe') }
        if (${env:ProgramFiles(x86)}) { $candidates += (Join-Path ${env:ProgramFiles(x86)} 'Python312\python.exe') }
        if ($env:SystemDrive) { $candidates += ($env:SystemDrive + '\Python312\python.exe') }
        # uv-managed CPython installs are commonly per-account and may not
        # appear in PythonCore. Inspect only the standard manager directory
        # (or its user's configured install root), never execute uv/download.
        $uvRoots=@()
        if ($env:APPDATA) { $uvRoots += (Join-Path $env:APPDATA 'uv\python') }
        if ($env:LOCALAPPDATA) { $uvRoots += (Join-Path $env:LOCALAPPDATA 'uv\python') }
        if ($env:UV_PYTHON_INSTALL_DIR) { $uvRoots += $env:UV_PYTHON_INSTALL_DIR }
        foreach ($uvRoot in $uvRoots | Select-Object -Unique) {
            try {
                if ($uvRoot -notmatch '^[A-Za-z]:\\') { continue }
                $uvDir=Get-Item -LiteralPath $uvRoot -Force
                if (!$uvDir.PSIsContainer -or ([IO.DriveInfo]::new([IO.Path]::GetPathRoot($uvDir.FullName))).DriveType -ne [IO.DriveType]::Fixed) { continue }
                $linked=$false; $cursor=$uvDir
                while ($cursor) {
                    if ($cursor.Attributes -band [IO.FileAttributes]::ReparsePoint) { $linked=$true; break }
                    $cursor=$cursor.Parent
                }
                if ($linked) { continue }
                foreach ($managed in Get-ChildItem -LiteralPath $uvDir.FullName -Directory -ErrorAction Stop |
                         Where-Object { $_.Name -match '^cpython-3\.12(?:\.|-)' -and !($_.Attributes -band [IO.FileAttributes]::ReparsePoint) }) {
                    $candidates += (Join-Path $managed.FullName 'python.exe')
                    $candidates += (Join-Path $managed.FullName 'install\python.exe')
                }
            } catch {}
        }
        if ($env:PYTHON) { $candidates += $env:PYTHON }
        foreach ($dir in $ordinaryPath) { $candidates += (Join-Path $dir 'python.exe') }
        if (!$python) {
            foreach ($candidate in $candidates | Select-Object -Unique) {
                $python = Test-Python $candidate
                if ($python) { break }
            }
        }
    }
    if (!$python) { throw 'No healthy installed Python 3.12 found. Install Python 3.12 for your account or use Start-ShipReady.cmd --python "C:\path\to\python.exe". Python 2.7, broken DLLs and copied venvs are not accepted.' }
    # Only this child process receives the adjusted PATH; ordinary Node/npm
    # paths stay available for the explicit first preparation.
    $env:Path = (@((Split-Path -Parent $python)) + $systemPath + $ordinaryPath | Select-Object -Unique) -join ';'
    if ($forward -notcontains '--setup-only' -and $forward -notcontains '--demo' -and
        !($forward -like '--internal-*')) {
        Enable-ShipReadyDefaultSol
    }
    if ($verifySol) {
        if ($forward.Count -or $personalTrial) { throw '--verify-sol requires no other workbench flags.' }
        $verified = Test-Python $venv $true
        if (!$verified) { throw '请先运行 Prepare-ShipReady.cmd，准备当前候选自己的 Python 环境。' }
        & $verified -B -m scripts.check_sol --status
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        & $verified -B -m scripts.check_sol --preview
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        $confirm = Read-Host '以上是将发送的全部内置合成请求（不含真实项目）。输入 YES 才执行模型验证，否则仅保留状态检查'
        if ($confirm -cne 'YES') { Write-Host '已取消模型调用。'; exit 0 }
        & $verified -B -m scripts.check_sol --all
        exit $LASTEXITCODE
    }
    & $python -I (Join-Path $PSScriptRoot 'scripts\launch.py') @forward
    exit $LASTEXITCODE
} catch {
    Write-Host ('[shipready] Startup stopped: ' + $_.Exception.Message) -ForegroundColor Red
    exit 1
}
