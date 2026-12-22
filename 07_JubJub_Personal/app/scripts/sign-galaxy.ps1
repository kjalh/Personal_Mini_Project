param(
    [string]$Sdk = "$HOME\AppData\Local\Android\Sdk",
    [string]$Jdk = "C:\jdk"
)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
$apk = Join-Path $root 'android/app/build/outputs/apk/release/app-release.apk'
if (!(Test-Path -LiteralPath $apk)) { throw 'Build :app:assembleRelease first.' }
$signer = Join-Path $Sdk 'build-tools/36.0.0/lib/apksigner.jar'
$out = Join-Path $root 'dist-galaxy'
$private = Join-Path $out 'private'
[IO.Directory]::CreateDirectory($private) | Out-Null
$key = Join-Path $private 'heeseung.p12'
$secret = Join-Path $private 'password.dpapi'
$target = Join-Path $out 'HeeseungRobot.apk'
if (!(Test-Path $secret)) {
    if (Test-Path $key) { throw 'Existing key needs its original password.' }
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $password = ConvertTo-SecureString ([Convert]::ToBase64String($bytes)) -AsPlainText -Force
    ConvertFrom-SecureString $password | Out-File -FilePath $secret -Encoding ascii -NoClobber
} elseif (!(Test-Path $key)) {
    throw 'Restore the original signing key before continuing.'
}
$password = Get-Content $secret | ConvertTo-SecureString
try {
    $env:HS_SIGN_PASSWORD = [Net.NetworkCredential]::new('', $password).Password
    if (!(Test-Path $key)) {
        & "$Jdk/bin/keytool.exe" -genkeypair -keystore $key -storetype PKCS12 -alias heeseung -keyalg RSA -keysize 3072 -validity 10000 -dname 'CN=Heeseung Robot' -storepass:env HS_SIGN_PASSWORD
        if ($LASTEXITCODE) { throw 'Key generation failed.' }
    }
    & "$Jdk/bin/java.exe" -jar $signer sign --ks $key --ks-pass env:HS_SIGN_PASSWORD --out $target $apk
    if ($LASTEXITCODE) { throw 'Signing failed.' }
} finally {
    Remove-Item Env:HS_SIGN_PASSWORD -ErrorAction SilentlyContinue
}
& "$Jdk/bin/java.exe" -jar $signer verify --print-certs $target
if ($LASTEXITCODE) { throw 'Signature verification failed.' }
Get-FileHash $target
