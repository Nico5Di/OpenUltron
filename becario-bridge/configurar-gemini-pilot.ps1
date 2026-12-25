# Pilot rápido con Gemini, solo para probar: el chat sigue con el Becario local.
# La key se pide en oculto y se guarda en ~/.openjarvis/cloud-keys.env.
param([switch]$NuevaKey)
$ErrorActionPreference = "Stop"
$keysDir = Join-Path $env:USERPROFILE ".openjarvis"
$keysPath = Join-Path $keysDir "cloud-keys.env"
New-Item -ItemType Directory -Force -Path $keysDir | Out-Null

$key = $null
if ((Test-Path $keysPath) -and -not $NuevaKey) {
    $existing = Get-Content $keysPath | Where-Object { $_ -match "^GEMINI_API_KEY=(.+)$" } | Select-Object -First 1
    if ($existing) { $key = ($existing -split "=", 2)[1].Trim() }
}
if (-not $key) {
    $secure = Read-Host "Pega tu Gemini API key (no se verá)" -AsSecureString
    $key = [Runtime.InteropServices.Marshal]::PtrToStringAuto(
        [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
}
if (-not $key) { throw "Sin key no hay prueba." }

$managed = @("GEMINI_API_KEY", "ULTRON_PILOT_PROVIDER", "ULTRON_PILOT_MODEL")
$lines = @()
if (Test-Path $keysPath) {
    $lines = Get-Content $keysPath | Where-Object {
        $name = ($_ -split "=", 2)[0].Trim()
        $managed -notcontains $name
    }
}
$lines += "GEMINI_API_KEY=$key"
$lines += "ULTRON_PILOT_PROVIDER=gemini"
$lines += "ULTRON_PILOT_MODEL=gemini-3.5-flash-lite"
Set-Content -Path $keysPath -Value $lines -Encoding utf8
Write-Host "Listo: Pilot usará gemini-3.5-flash-lite de Gemini. El chat sigue local."
Write-Host "Para volver a Pilot local: borra ULTRON_PILOT_PROVIDER de $keysPath y reinicia Ultron."
