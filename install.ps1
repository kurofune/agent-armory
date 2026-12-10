$ErrorActionPreference = 'Stop'

function Invoke-Checked {
    param(
        [Parameter(Mandatory = $true)][string]$Exe,
        [string[]]$Arguments = @()
    )
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}

$origPath = $env:Path
$repo = if ($env:ARMORY_REPO) { $env:ARMORY_REPO } else { 'https://github.com/kurofune/agent-armory.git' }
$targetHome = if ($env:ARMORY_HOME) { $env:ARMORY_HOME } else { $HOME }
$store = if ($env:AGENTS_STORE) { $env:AGENTS_STORE } else { Join-Path $targetHome '.agents' }

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Error 'armory install: git is required. Install git (winget install Git.Git) and re-run.'
    exit 1
}

$candidateBins = @(
    $env:UV_TOOL_BIN_DIR,
    (Join-Path $HOME '.local\bin'),
    (Join-Path $HOME '.cargo\bin')
) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }

foreach ($dir in $candidateBins) {
    if (($env:Path -split ';') -notcontains $dir) {
        $env:Path = "$dir;$env:Path"
    }
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host 'armory install: installing uv...'
    Invoke-Expression (Invoke-RestMethod 'https://astral.sh/uv/install.ps1')
    $env:Path = "$(Join-Path $HOME '.local\bin');$(Join-Path $HOME '.cargo\bin');$env:Path"
}

$backup = $null
$existingItem = Get-Item -LiteralPath $store -Force -ErrorAction SilentlyContinue
if ((Test-Path -LiteralPath (Join-Path $store '.git')) -and (Test-Path -LiteralPath (Join-Path $store 'harnesses.toml'))) {
    Write-Host "armory install: using existing Agent Armory checkout at $store"
} elseif ($null -ne $existingItem) {
    $isEmptyDir = $existingItem.PSIsContainer -and -not ($existingItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -and (@(Get-ChildItem -LiteralPath $store -Force).Count -eq 0)
    if ($isEmptyDir) {
        Remove-Item -LiteralPath $store
    } else {
        $backup = "$store.bak"
        if (Get-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue) {
            $backup = "$store.bak-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
        }
        Write-Host "armory install: moving existing $store -> $backup"
        Move-Item -LiteralPath $store -Destination $backup
    }
}

if (-not (Test-Path -LiteralPath $store)) {
    Write-Host "armory install: cloning $repo -> $store"
    Invoke-Checked git @('clone', $repo, $store)
}

Invoke-Checked uv @('tool', 'install', '--editable', '--force', $store)
Invoke-Checked uv @('tool', 'update-shell')

$binDir = (& uv tool dir --bin).Trim()
$armoryBin = Join-Path $binDir 'armory.exe'
if (-not (Test-Path -LiteralPath $armoryBin)) {
    $armoryBin = (Get-Command armory).Source
}

if ($backup) {
    Invoke-Checked $armoryBin @('migrate', $backup)
}
Invoke-Checked $armoryBin @('apply')
Invoke-Checked $armoryBin @('doctor')

if (($origPath -split ';') -notcontains $binDir) {
    Write-Host ""
    Write-Host "Open a new PowerShell window (or run: `$env:Path = `"$binDir;`$env:Path`") to use armory in this shell."
}
