param([string]$Jdk = 'C:\jdk', [string]$Sdk = "$HOME\AppData\Local\Android\Sdk")
$ErrorActionPreference = 'Stop'
$base = 'C:\Temp\HeeseungAndroid'
$env:JAVA_HOME = $Jdk
$env:ANDROID_HOME = "$base\a"
$env:GRADLE_USER_HOME = "$base\gradle"
$env:TEMP = "$base\tmp"
$env:TMP = $env:TEMP
$env:NODE_ENV = 'production'
$env:EXPO_NO_TELEMETRY = '1'
$env:CI = '1'
foreach ($dir in $env:TEMP, $env:ANDROID_HOME, $env:GRADLE_USER_HOME) {
    [IO.Directory]::CreateDirectory($dir) | Out-Null
}
foreach ($part in 'ndk','platforms','platform-tools','build-tools','licenses') {
    $link = Join-Path $env:ANDROID_HOME $part
    if (!(Test-Path $link)) {
        New-Item -ItemType Junction -Path $link -Target (Join-Path $Sdk $part) | Out-Null
    }
}
if (!(Test-Path "$env:ANDROID_HOME\cmake")) {
    Copy-Item -LiteralPath "$Sdk\cmake" -Destination "$env:ANDROID_HOME\cmake" -Recurse
}
Push-Location (Split-Path $PSScriptRoot)
try {
    & .\node_modules\.bin\expo.cmd prebuild --no-install --platform android
    if ($LASTEXITCODE) { throw 'Expo prebuild failed.' }
    Set-Location android
    & .\gradlew.bat -I ../scripts/galaxy.gradle :app:assembleRelease -PreactNativeArchitectures=arm64-v8a --max-workers=4 --console=plain
    if ($LASTEXITCODE) { throw 'Android build failed.' }
    & "$PSScriptRoot/sign-galaxy.ps1" -Sdk $Sdk -Jdk $Jdk
} finally {
    Pop-Location
}
