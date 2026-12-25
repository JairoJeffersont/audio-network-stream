#Requires -Version 5.1
<#
.SYNOPSIS
    Constrói o executável Windows (PyInstaller) e, opcionalmente, o instalador
    Inno Setup do Audio Network Stream.

.DESCRIPTION
    Execute no Windows 10/11 x64, a partir de qualquer diretório:
        powershell -ExecutionPolicy Bypass -File packaging\windows\build_windows.ps1

    O script cria (se necessário) o venv .venv-win na raiz do projeto, instala
    as dependências de desenvolvimento e gera:
        dist\AudioNetworkStream\AudioNetworkStream.exe   (pasta portátil)
        dist\windows\AudioNetworkStream-Setup-<versão>-x64.exe  (com Inno Setup)

    Requer Python 3.11+ (py launcher ou python no PATH) e internet para o pip.
    Para o instalador, requer Inno Setup 6 (winget install JRSoftware.InnoSetup
    ou https://jrsoftware.org/isdl.php).

.PARAMETER SkipTests
    Não executa a suíte de testes antes de empacotar.

.PARAMETER SkipInstaller
    Gera apenas a pasta portátil, sem compilar o instalador Inno Setup.

.PARAMETER RecreateVenv
    Apaga e recria o venv .venv-win.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File packaging\windows\build_windows.ps1 -SkipTests
#>
param(
    [switch]$SkipTests,
    [switch]$SkipInstaller,
    [switch]$RecreateVenv
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Set-Location $Root
Write-Host "==> Projeto: $Root"

# ------------------------------------------------------------------ Python / venv
$Venv = if ($env:VENV) { $env:VENV } else { Join-Path $Root ".venv-win" }
if ($RecreateVenv -and (Test-Path $Venv)) {
    Remove-Item -Recurse -Force $Venv
}
if (-not (Test-Path $Venv)) {
    Write-Host "==> Criando venv em $Venv"
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) {
        & py -3 -m venv $Venv
    } else {
        & python -m venv $Venv
    }
    if ($LASTEXITCODE -ne 0) { throw "Falha ao criar o venv. Instale o Python 3.11+ (64 bits)." }
}
$Py = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $Py)) { throw "Python do venv não encontrado: $Py" }

Write-Host "==> Instalando dependências (pip install -e .[dev])"
& $Py -m pip install --disable-pip-version-check --quiet --upgrade pip
& $Py -m pip install --disable-pip-version-check --quiet -e ".[dev]"
if ($LASTEXITCODE -ne 0) { throw "Falha ao instalar dependências." }

$Version = (& $Py -c "from audio_network_stream import __version__; print(__version__)").Trim()
if ($LASTEXITCODE -ne 0 -or -not $Version) { throw "Não foi possível obter a versão do pacote." }
Write-Host "==> Audio Network Stream $Version"

# ------------------------------------------------------------------ testes
if (-not $SkipTests) {
    Write-Host "==> Executando testes (sem slow/browser)"
    & $Py -m pytest -m "not slow and not browser" -q -p no:cacheprovider
    if ($LASTEXITCODE -ne 0) { throw "Os testes falharam; build interrompido." }
}

# ------------------------------------------------------------------ PyInstaller
Write-Host "==> PyInstaller"
& $Py -m PyInstaller --noconfirm --clean `
    --workpath (Join-Path $Root "build\pyinstaller") `
    --distpath (Join-Path $Root "dist") `
    (Join-Path $Root "packaging\audio_network_stream.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller falhou." }

$Exe = Join-Path $Root "dist\AudioNetworkStream\AudioNetworkStream.exe"
if (-not (Test-Path $Exe)) { throw "Executável não gerado: $Exe" }
$proc = Start-Process -FilePath $Exe -ArgumentList "--version" -Wait -PassThru
if ($proc.ExitCode -ne 0) { throw "O executável retornou código $($proc.ExitCode) em --version." }
Write-Host "==> Executável gerado: $Exe"

# Pacote portátil (.zip) da pasta gerada
$WindowsDist = Join-Path $Root "dist\windows"
New-Item -ItemType Directory -Force -Path $WindowsDist | Out-Null
$PortableZip = Join-Path $WindowsDist "AudioNetworkStream-$Version-portable-x64.zip"
if (Test-Path $PortableZip) { Remove-Item $PortableZip }
Compress-Archive -Path (Join-Path $Root "dist\AudioNetworkStream") -DestinationPath $PortableZip
Write-Host "==> Pacote portátil gerado: $PortableZip"

# ------------------------------------------------------------------ Inno Setup
if (-not $SkipInstaller) {
    $Iscc = $null
    foreach ($candidate in @(
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
    )) {
        if ($candidate -and (Test-Path $candidate)) { $Iscc = $candidate; break }
    }
    if (-not $Iscc) {
        $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
        if ($cmd) { $Iscc = $cmd.Source }
    }
    if (-not $Iscc) {
        throw "Inno Setup 6 (ISCC.exe) não encontrado. Instale com 'winget install JRSoftware.InnoSetup' ou use -SkipInstaller."
    }
    Write-Host "==> Inno Setup: $Iscc"
    & $Iscc "/DMyAppVersion=$Version" (Join-Path $Root "packaging\windows\installer.iss")
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup falhou." }
    $Installer = Join-Path $Root "dist\windows\AudioNetworkStream-Setup-$Version-x64.exe"
    if (-not (Test-Path $Installer)) { throw "Instalador não gerado: $Installer" }
    Write-Host "==> Instalador gerado: $Installer"
}

Write-Host "==> Build Windows concluído com sucesso."
