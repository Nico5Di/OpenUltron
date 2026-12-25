# Arranca la cadena completa: Qwen (llama.cpp) + voz Dave (Pocket TTS) +
# opencode serve (Becario) + puente + Ultron. PowerShell 7.
# Todo escucha solo en 127.0.0.1.
param([switch]$SoloUltron)
$ErrorActionPreference = "Stop"

$installDir = Join-Path $env:USERPROFILE "OpenUltron-becario"
$stateDir = Join-Path $env:USERPROFILE "IA-local\becario-bridge"
$kitDir = Join-Path $env:USERPROFILE "IA-local\kit"
$config = Get-Content (Join-Path $stateDir "config.json") -Raw | ConvertFrom-Json

function Test-Listening([int]$Port) {
    [bool](Get-NetTCPConnection -LocalAddress "127.0.0.1" -LocalPort $Port `
        -State Listen -ErrorAction SilentlyContinue)
}

function Find-OpenCode {
    $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if ($machinePath -or $userPath) {
        $env:Path = (@($machinePath, $userPath) | Where-Object { $_ }) -join ";"
    }
    $command = Get-Command opencode -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    $candidates = @(
        (Join-Path $env:USERPROFILE ".opencode\bin\opencode.exe"),
        (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\opencode.exe")
    )
    foreach ($candidate in $candidates) {
        if (Test-Path $candidate -PathType Leaf) { return $candidate }
    }
    throw "No encuentro OpenCode instalado."
}

# 1. Modelo Qwen + voz Dave: los arranca el kit del Becario si está.
#    Con -SoloUltron se salta todo el Becario (Pilot NVIDIA no lo necesita).
if (-not $SoloUltron) {
$qwenPs1 = Join-Path $kitDir "qwen.ps1"
if (Test-Path $qwenPs1) {
    Write-Host "Arrancando Qwen ..." -ForegroundColor Cyan
    & $qwenPs1 -NoBrowser
} else {
    Write-Host "Aviso: no está $qwenPs1; asegúrate de que llama.cpp corre." -ForegroundColor Yellow
}

$pocketDir = Join-Path $env:USERPROFILE "IA-local\pocket-tts"
$pocketExe = Get-ChildItem -Path $pocketDir -Recurse -Filter "pocket-tts.exe" `
    -ErrorAction SilentlyContinue | Select-Object -First 1
if ($pocketExe -and -not (Test-Listening 8765)) {
    $dave24 = Join-Path $env:USERPROFILE "IA-local\becario-voz\dave-24l.safetensors"
    $dave = Join-Path $env:USERPROFILE "IA-local\becario-voz\dave.safetensors"
    if (Test-Path $dave24) { $lang = "spanish_24l"; $voice = $dave24 }
    elseif (Test-Path $dave) { $lang = "spanish"; $voice = $dave }
    else { $lang = "spanish"; $voice = "lola" }
    Write-Host "Arrancando voz Dave ($lang) ..." -ForegroundColor Cyan
    Start-Process -FilePath $pocketExe.FullName -WindowStyle Hidden `
        -ArgumentList @("serve", "--host", "127.0.0.1", "--port", "8765",
            "--language", $lang, "--default-voice", $voice) | Out-Null
}

# 2. OpenCode como servidor, con contraseña local y en la carpeta del usuario
#    (acceso amplio, como qwen-aqui; los permisos se rechazan por voz).
if (-not (Test-Listening 4096)) {
    Write-Host "Arrancando opencode serve ..." -ForegroundColor Cyan
    $env:OPENCODE_SERVER_PASSWORD = $config.opencode_password
    $env:OPENCODE_ENABLE_EXA = "1"
    Start-Process -FilePath (Find-OpenCode) -WindowStyle Hidden `
        -WorkingDirectory $env:USERPROFILE `
        -ArgumentList @("serve", "--hostname", "127.0.0.1", "--port", "4096") `
        -RedirectStandardOutput (Join-Path $stateDir "opencode.log") `
        -RedirectStandardError (Join-Path $stateDir "opencode.err.log") | Out-Null
    Remove-Item Env:OPENCODE_SERVER_PASSWORD -ErrorAction SilentlyContinue
}

# 3. Puente.
if (-not (Test-Listening 8790)) {
    Write-Host "Arrancando el puente ..." -ForegroundColor Cyan
    $python = Join-Path $installDir ".venv\Scripts\python.exe"
    if (-not (Test-Path $python)) { $python = "python" }
    Start-Process -FilePath $python -WindowStyle Hidden `
        -ArgumentList @((Join-Path $installDir "becario-bridge\bridge.py")) `
        -RedirectStandardOutput (Join-Path $stateDir "bridge.log") `
        -RedirectStandardError (Join-Path $stateDir "bridge.err.log") | Out-Null
}

}

# 4. Ultron.
Write-Host "Arrancando Ultron ..." -ForegroundColor Cyan
Start-Process -FilePath (Join-Path $installDir "Start Ultron.cmd") `
    -WorkingDirectory $installDir | Out-Null
if ($SoloUltron) { Write-Host "Solo Ultron en marcha (sin Qwen ni Becario)." -ForegroundColor Green }
else { Write-Host "Cadena en marcha. Di «Ultron» y habla con el Becario." -ForegroundColor Green }
