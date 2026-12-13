param([string]$TestRoot = $env:TEMP)
$ErrorActionPreference = 'Stop'
# Isolated command doubles only; never starts WSL or installs anything.
$source = Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts\deploy_qe.ps1'
$temporary = Join-Path $TestRoot ('qe-wrapper-' + [Guid]::NewGuid().ToString('N'))
$scriptDirectory = Join-Path $temporary 'project with spaces\scripts'
New-Item -ItemType Directory -Path $scriptDirectory -Force | Out-Null
$entry = Join-Path $scriptDirectory 'deploy_qe.ps1'
Copy-Item -LiteralPath $source -Destination $entry
$global:qeWrapperScenario = ''
$global:qeWrapperCalls = @()
function Get-Command { param($Name, $ErrorAction) if ($global:qeWrapperScenario -ne 'missing-wsl') { [pscustomobject]@{Name=$Name} } }
function Test-Path { param($LiteralPath) $global:qeWrapperScenario -ne 'no-distributions' }
function Get-PSDrive {
    param($Name)
    $free = 100GB
    if ($global:qeWrapperScenario -eq 'low-disk-c' -and $Name -eq 'C') { $free = 1GB }
    elseif ($global:qeWrapperScenario -eq 'low-disk-backing' -and $Name -eq 'D') { $free = 1GB }
    elseif ($global:qeWrapperScenario -eq 'low-c-but-d-ok' -and $Name -eq 'C') { $free = 2GB }
    elseif ($global:qeWrapperScenario -eq 'tiny-c-on-d' -and $Name -eq 'C') { $free = 512MB }
    [pscustomobject]@{Free=$free}
}
function Get-ChildItem {
    param($LiteralPath)
    if ($global:qeWrapperScenario -in @('auto-default', 'auto-ambiguous')) {
        return @(
            [pscustomobject]@{PSPath='mock-reg-1'; PSChildName='{guid-1}'},
            [pscustomobject]@{PSPath='mock-reg-2'; PSChildName='{guid-2}'}
        )
    }
    [pscustomobject]@{PSPath='mock-reg-1'; PSChildName='{guid-1}'}
}
function Get-ItemProperty {
    param([Alias('LiteralPath')]$Path, $ErrorAction)
    if ($Path -like '*\Lxss') {
        if ($global:qeWrapperScenario -eq 'auto-default') {
            return [pscustomobject]@{DefaultDistribution='{guid-2}'}
        }
        return [pscustomobject]@{}
    }
    if ($Path -eq 'mock-reg-2') {
        return [pscustomobject]@{DistributionName='Ubuntu'; Version=2; BasePath='D:\mock-ubuntu'}
    }
    $base = if ($global:qeWrapperScenario -eq 'low-disk-c') { 'C:\mock-wsl' }
            elseif ($global:qeWrapperScenario -eq 'volume-backing') { '\\?\Volume{12345678-1234-1234-1234-1234567890ab}\wsl' }
            else { 'D:\mock-wsl' }
    [pscustomobject]@{
        DistributionName=$(if ($global:qeWrapperScenario -eq 'wrong-distribution') {'Other'} else {'Test Linux'})
        Version=$(if ($global:qeWrapperScenario -eq 'wsl1') {1} else {2})
        BasePath=$base
    }
}
function wsl.exe {
    $global:qeWrapperCalls += ,$args
    if ($global:qeWrapperScenario -eq 'wslpath-fail' -and ($args -contains 'wslpath')) {
        $global:LASTEXITCODE = 1
        return $null
    }
    $global:LASTEXITCODE = 0
    if ($args -contains 'wslpath') { '/mnt/d/project with spaces' }
}
$results = @()
foreach ($item in @(
    @('missing-wsl', 'Missing WSL', 'Test Linux'),
    @('no-distributions', 'No WSL distributions', 'Test Linux'),
    @('wrong-distribution', 'available: Other', 'Test Linux'),
    @('wsl1', 'requires an existing WSL2', 'Test Linux'),
    @('low-disk-c', '5 GiB', 'Test Linux'),
    @('low-disk-backing', '3 GiB', 'Test Linux'),
    @('tiny-c-on-d', '1 GiB', 'Test Linux'),
    @('auto-ambiguous', 'Test Linux, Ubuntu', '')
)) {
    $global:qeWrapperScenario = $item[0]
    $global:qeWrapperCalls = @()
    $message = ''
    try {
        if ($item[2]) { & $entry -Distribution $item[2] } else { & $entry }
    } catch { $message = $_.Exception.Message }
    if (-not $message.Contains($item[1])) { throw "Wrong diagnostic for $($item[0]): $message" }
    if ($global:qeWrapperCalls.Count -ne 0) { throw "WSL started after failed prerequisite: $($item[0])" }
    $results += [pscustomobject]@{test=$item[0];passed=$true;diagnostic=$message;wsl_calls=0}
}
$global:qeWrapperScenario = 'wslpath-fail'
$global:qeWrapperCalls = @()
$message = ''
try { & $entry -Distribution 'Test Linux' } catch { $message = $_.Exception.Message }
if (-not $message.Contains('wslpath exit code 1')) { throw "Wrong wslpath diagnostic: $message" }
$results += [pscustomobject]@{test='wslpath-fail';passed=$true;diagnostic=$message;wsl_calls=$global:qeWrapperCalls.Count}

foreach ($okCase in @('auto-default', 'low-c-but-d-ok', 'volume-backing')) {
    $global:qeWrapperScenario = $okCase
    $global:qeWrapperCalls = @()
    if ($okCase -eq 'auto-default') { & $entry -WarningAction SilentlyContinue }
    else { & $entry -Distribution 'Test Linux' -WarningAction SilentlyContinue }
    if ($global:qeWrapperCalls.Count -ne 2) { throw "Expected 2 WSL calls for $okCase" }
    if ($okCase -eq 'auto-default' -and $global:qeWrapperCalls[0][1] -ne 'Ubuntu') {
        throw "Auto-detect picked wrong distro: $($global:qeWrapperCalls[0][1])"
    }
    $results += [pscustomobject]@{test=$okCase;passed=$true;wsl_calls=$global:qeWrapperCalls.Count}
}
$global:qeWrapperScenario = 'success'
$global:qeWrapperCalls = @()
& $entry -Distribution 'Test Linux' -ProjectRoot '\\wsl.localhost\Test Linux\home\user\simjecture'
if ($global:qeWrapperCalls.Count -ne 1) { throw 'UNC wsl.localhost path should skip wslpath' }
if ($global:qeWrapperCalls[0] -notcontains '/home/user/simjecture/skills/quantum-espresso/scripts/deploy.sh') {
    throw 'UNC wsl.localhost path converted incorrectly'
}
$results += [pscustomobject]@{test='unc-wsl-localhost';passed=$true;wsl_calls=1}

$global:qeWrapperScenario = 'success'
$global:qeWrapperCalls = @()
& $entry -Distribution 'Test Linux' -Uv '/tools with spaces/uv' -ApplicationEnvironment '/app with spaces' -RuntimeBase '/runtime with spaces' -BubblewrapDirectory '/bubblewrap with spaces'
if ($global:qeWrapperCalls.Count -ne 2) { throw 'Expected path conversion and deployment only' }
$actual = $global:qeWrapperCalls[1]
foreach ($expected in @('UV_PROJECT_ENVIRONMENT=/app with spaces', '/mnt/d/project with spaces/skills/quantum-espresso/scripts/deploy.sh', '/tools with spaces/uv', '/runtime with spaces', '/bubblewrap with spaces')) {
    if ($actual -notcontains $expected) { throw "Lost argument boundary: $expected" }
}
$results += [pscustomobject]@{test='success-space-paths';passed=$true;wsl_calls=2}
$results | ConvertTo-Json -Depth 5
