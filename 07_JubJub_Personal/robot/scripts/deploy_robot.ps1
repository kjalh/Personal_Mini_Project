# PC에서 로봇으로 새 코드를 보냅니다. 기본은 비교만 하고, -Apply를 붙여야 설치합니다.
#   powershell -ExecutionPolicy Bypass -File robot\scripts\deploy_robot.ps1             비교만
#   powershell -ExecutionPolicy Bypass -File robot\scripts\deploy_robot.ps1 -Apply      백업 후 설치
#   powershell -ExecutionPolicy Bypass -File robot\scripts\deploy_robot.ps1 -Rollback   직전 백업으로 복구
param(
    [string]$Robot = 'ubuntu@192.168.0.234',
    [switch]$Apply,
    [switch]$Rollback
)
$ErrorActionPreference = 'Stop'
if ($Apply -and $Rollback) { throw '-Apply와 -Rollback은 함께 쓸 수 없습니다.' }
$robotDir = Split-Path $PSScriptRoot -Parent
$mode = if ($Rollback) { 'rollback' } elseif ($Apply) { 'apply' } else { 'check' }

if ($mode -ne 'check') {
    Write-Host '로봇 프로그램이 재시작되고 팔이 움직일 수 있습니다. 순찰이 멈춰 있고 주변이 비었는지 확인하세요.' -ForegroundColor Yellow
    if ((Read-Host '계속하려면 y') -ne 'y') { return }
}

$archive = Join-Path $env:TEMP 'jubjub_update.tar.gz'
& "$env:SystemRoot\System32\tar.exe" -czf $archive --exclude __pycache__ --exclude .pytest_cache -C $robotDir src scripts/install_update.sh
if ($LASTEXITCODE -ne 0) { throw '압축에 실패했습니다.' }
try {
    scp $archive "${Robot}:jubjub_update.tar.gz"
    if ($LASTEXITCODE -ne 0) { throw '로봇에 보내지 못했습니다. 전원과 Wi-Fi를 확인하세요.' }
    ssh -t $Robot "rm -rf ~/jubjub_update && mkdir ~/jubjub_update && tar -xzf ~/jubjub_update.tar.gz -C ~/jubjub_update && bash ~/jubjub_update/scripts/install_update.sh $mode"
    if ($LASTEXITCODE -ne 0) { throw '로봇에서 실패했습니다. 위 내용을 확인하세요.' }
    if ($mode -eq 'check') {
        $current = Join-Path $env:TEMP 'jubjub_current.tar.gz'
        scp "${Robot}:jubjub_current.tar.gz" $current
        if ($LASTEXITCODE -ne 0) { throw '로봇의 현재 코드를 가져오지 못했습니다.' }
        Write-Host "로봇의 현재 코드를 가져왔습니다: $current"
    }
} finally {
    Remove-Item $archive -ErrorAction SilentlyContinue
}
