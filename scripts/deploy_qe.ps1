param(
    [string]$Distribution = "",
    [string]$Uv = "uv",
    [string]$RuntimeBase = "",
    [string]$ApplicationEnvironment = "",
    [string]$BubblewrapDirectory = "",
    [string]$ProjectRoot = ""
)
$ErrorActionPreference = "Stop"
if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    throw "Missing WSL. Configure WSL2 and a Linux x86_64 distribution (see docs/getting-started/installation.md), then retry."
}
$distributionKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss'
if (-not (Test-Path -LiteralPath $distributionKey)) {
    throw "No WSL distributions are registered. Configure WSL2 first; use wsl --list --verbose and select a distribution with -Distribution."
}
$records = @(Get-ChildItem -LiteralPath $distributionKey |
    ForEach-Object {
        $item = Get-ItemProperty -LiteralPath $_.PSPath
        if ($item -and $item.PSObject.Properties['DistributionName']) {
            [pscustomobject]@{
                Guid             = $_.PSChildName
                DistributionName = [string]$item.DistributionName
                Version          = $item.Version
                BasePath         = [string]$item.BasePath
            }
        }
    })
if ($records.Count -eq 0) {
    throw "No WSL distributions are registered. Configure WSL2 first; use wsl --list --verbose and select a distribution with -Distribution."
}
$availableNames = ($records | ForEach-Object { $_.DistributionName }) -join ", "
$distributionRecord = $null
if ([string]::IsNullOrWhiteSpace($Distribution)) {
    $lxssRoot = Get-ItemProperty -LiteralPath $distributionKey -ErrorAction SilentlyContinue
    $defaultGuid = if ($lxssRoot -and $lxssRoot.PSObject.Properties['DefaultDistribution']) {
        [string]$lxssRoot.DefaultDistribution
    } else { "" }
    if ($defaultGuid) {
        $distributionRecord = $records | Where-Object { $_.Guid -ieq $defaultGuid } | Select-Object -First 1
    }
    if (-not $distributionRecord) {
        $wsl2Records = @($records | Where-Object { $_.Version -eq 2 })
        if ($wsl2Records.Count -eq 1) { $distributionRecord = $wsl2Records[0] }
    }
    if (-not $distributionRecord) {
        throw "Could not auto-detect a default WSL2 distribution (available: $availableNames). Run 'wsl --list --verbose' and retry with -Distribution <name>."
    }
    $Distribution = $distributionRecord.DistributionName
} else {
    $distributionRecord = $records | Where-Object { $_.DistributionName -eq $Distribution } | Select-Object -First 1
    if (-not $distributionRecord) {
        throw "Selected WSL distribution '$Distribution' not found (available: $availableNames). Run wsl --list --verbose and retry with -Distribution <existing-name>. Configure WSL2 first if none exist."
    }
}
if ($distributionRecord.Version -ne 2) {
    throw "QE setup requires an existing WSL2 distribution. Run 'wsl --list --verbose' to check available distributions, then retry with -Distribution <name>."
}
# Windows physical reserves must pass before WSL startup or any package action.
$backingPath = [string]$distributionRecord.BasePath
if ($backingPath.StartsWith('\\?\')) { $backingPath = $backingPath.Substring(4) }
$backingDrive = ""
if ($backingPath -match '^([A-Za-z]):') { $backingDrive = $Matches[1].ToUpperInvariant() }
if ($backingDrive -eq 'C') {
    if ((Get-PSDrive C).Free -lt 5GB) {
        throw "QE setup blocked: restore at least 5 GiB free on Windows C: before starting WSL."
    }
} elseif ($backingDrive) {
    if ((Get-PSDrive $backingDrive).Free -lt 3GB) {
        throw "QE setup blocked: the WSL backing volume ${backingDrive}: needs at least 3 GiB free."
    }
    $cFree = (Get-PSDrive C).Free
    if ($cFree -lt 1GB) {
        throw "QE setup blocked: restore at least 1 GiB free on Windows C: before starting WSL."
    }
    if ($cFree -lt 5GB) {
        Write-Warning "Windows C: has less than 5 GiB free; continuing because WSL backing volume ${backingDrive}: has sufficient free space."
    }
} else {
    Write-Warning "Cannot verify free space on non-drive WSL backing path '$backingPath'; ensure at least 3 GiB free before continuing."
    if ((Get-PSDrive C).Free -lt 1GB) {
        throw "QE setup blocked: restore at least 1 GiB free on Windows C: before starting WSL."
    }
}
$project = if ($ProjectRoot) { $ProjectRoot } else { Split-Path -Parent $PSScriptRoot }
$linuxProject = ""
if ($project -match '^\\\\(?:wsl\.localhost|wsl\$)\\([^\\]+)(?:\\(.*))?$') {
    $uncDistro = $Matches[1]
    $uncRest = $Matches[2]
    if ($uncDistro -ine $Distribution) {
        throw "Project checkout is inside WSL distribution '$uncDistro', which differs from selected distribution '$Distribution'. Pass -Distribution $uncDistro or run from inside WSL."
    }
    $linuxProject = if ([string]::IsNullOrEmpty($uncRest)) { "/" } else { "/" + ($uncRest -replace '\\', '/') }
} else {
    $rawLinuxProject = & wsl.exe -d $Distribution --exec wslpath -a $project
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace(($rawLinuxProject | Out-String))) {
        throw "Cannot convert project path '$project' inside WSL distribution '$Distribution' (wslpath exit code $LASTEXITCODE)."
    }
    $linuxProject = (($rawLinuxProject | Select-Object -First 1) -as [string]).Trim()
}
$arguments = @()
if ($ApplicationEnvironment) {
    $arguments += @("env", "UV_PROJECT_ENVIRONMENT=$ApplicationEnvironment")
}
$arguments += @("/bin/bash", "$linuxProject/skills/quantum-espresso/scripts/deploy.sh",
    "--project-root", $linuxProject, "--uv", $Uv)
if ($RuntimeBase) { $arguments += @("--runtime-base", $RuntimeBase) }
if ($BubblewrapDirectory) { $arguments += @("--bubblewrap-dir", $BubblewrapDirectory) }
& wsl.exe -d $Distribution --exec @arguments
if ($LASTEXITCODE -ne 0) { throw "QE deployment failed; inspect installer diagnostics" }
