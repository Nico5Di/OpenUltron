# Instala OpenUltron (fork de Nico, rama becario-edition) y el puente con
# el Becario. PowerShell 7. No pide ninguna clave de nube: el cerebro es
# Qwen local vía OpenCode. Las claves locales se generan en este PC y no
# salen de él.
$ErrorActionPreference = "Stop"

$repoUrl = "https://github.com/Nico5Di/OpenUltron.git"
$installDir = Join-Path $env:USERPROFILE "OpenUltron-becario"
$stateDir = Join-Path $env:USERPROFILE "IA-local\becario-bridge"

foreach ($tool in @("git", "uv", "node")) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "Falta $tool en el PATH. Instálalo y vuelve a ejecutar este script."
    }
}

if (Test-Path (Join-Path $installDir ".git")) {
    Write-Host "Actualizando $installDir ..." -ForegroundColor Cyan
    git -C $installDir fetch origin becario-edition
    git -C $installDir checkout becario-edition
    git -C $installDir pull --ff-only origin becario-edition
} else {
    Write-Host "Clonando el fork en $installDir ..." -ForegroundColor Cyan
    git clone --branch becario-edition $repoUrl $installDir
}

Write-Host "Instalando dependencias de Ultron (uv) ..." -ForegroundColor Cyan
Push-Location $installDir
try {
    uv sync --extra desktop --extra voice --extra ultron-desktop --extra browser
    if ($LASTEXITCODE -ne 0) { throw "uv sync falló" }
    Push-Location frontend
    try {
        npx -y npm@11.19.0 install
        if ($LASTEXITCODE -ne 0) { throw "npm install falló" }
    } finally { Pop-Location }
} finally { Pop-Location }

# Claves locales: una para que Ultron hable con el puente y otra para que
# el puente hable con opencode serve. Se generan aquí, se quedan aquí.
New-Item -ItemType Directory -Force $stateDir | Out-Null
$configPath = Join-Path $stateDir "config.json"
if (Test-Path $configPath) {
    $config = Get-Content $configPath -Raw | ConvertFrom-Json
} else {
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $bytes = New-Object byte[] 24
    $rng.GetBytes($bytes); $bridgeKey = [Convert]::ToBase64String($bytes)
    $rng.GetBytes($bytes); $opencodePassword = [Convert]::ToBase64String($bytes)
    $config = [pscustomobject]@{
        bridge_key = $bridgeKey
        opencode_password = $opencodePassword
    }
    $config | ConvertTo-Json | Set-Content $configPath -Encoding UTF8
    Write-Host "Claves locales generadas en $configPath" -ForegroundColor Green
}

# Apuntar Ultron al puente, conservando el resto de cloud-keys.env.
$keysDir = Join-Path $env:USERPROFILE ".openjarvis"
New-Item -ItemType Directory -Force $keysDir | Out-Null
$keysPath = Join-Path $keysDir "cloud-keys.env"
$managed = @("ULTRON_PROVIDER", "ULTRON_API_BASE", "ULTRON_API_KEY", "ULTRON_BRAIN_MODEL")
$lines = @()
if (Test-Path $keysPath) {
    $lines = Get-Content $keysPath | Where-Object {
        $name = ($_ -split "=", 2)[0].Trim()
        $managed -notcontains $name
    }
}
$lines += @(
    "ULTRON_PROVIDER=custom",
    "ULTRON_API_BASE=http://127.0.0.1:8790/v1",
    "ULTRON_API_KEY=$($config.bridge_key)",
    "ULTRON_BRAIN_MODEL=becario"
)
$lines | Set-Content $keysPath -Encoding UTF8
Write-Host "Ultron apuntado al puente en $keysPath" -ForegroundColor Green

Write-Host ""
Write-Host "Listo. Arranca todo con:" -ForegroundColor Cyan
Write-Host "  pwsh -ExecutionPolicy Bypass -File `"$installDir\becario-bridge\arrancar-becario-ultron.ps1`""
Write-Host "En Ultron: ajustes -> Language you speak: Español (España);"
Write-Host "Voice engine: Becario (Dave, vía puente local). Sin Gmail ni Pilot de momento."
