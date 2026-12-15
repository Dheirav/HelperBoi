# HelperBoi setup for Windows: builds .venv, installs the requirements, and says what is still missing.
#
# Run from the project folder:   powershell -ExecutionPolicy Bypass -File setup.ps1
#
# Dependencies go in .venv and nowhere else, and the program is started with .venv\Scripts\python.exe by path, so it
# cannot fall back to another Python. Nothing here installs Ollama or a model: those are large downloads and the
# person should choose them, so the script checks for them and prints the command.
$ErrorActionPreference = "Continue"   # native commands are checked by exit code below; "Stop" turns harmless stderr into errors in Windows PowerShell 5.1
Set-Location -Path $PSScriptRoot

# Python 3.12 or newer: the code writes backslashes inside f-string expressions, which older versions reject.
$python = $null
foreach ($candidate in @(@("py", "-3"), @("python"))) {
    $exe = $candidate[0]
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    $extra = @($candidate | Select-Object -Skip 1)
    $version = & $exe @extra -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
    if ($LASTEXITCODE -eq 0 -and [version]$version -ge [version]"3.12") { $python = $candidate; break }
}
if (-not $python) {
    Write-Host "Python 3.12 or newer was not found. Install it from https://www.python.org/downloads/ and run this again."
    exit 1
}
$exe = $python[0]
$extra = @($python | Select-Object -Skip 1)

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    & $exe @extra -m venv .venv
    if ($LASTEXITCODE -ne 0) { Write-Host "Could not create .venv."; exit 1 }
}
& .venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt
if ($LASTEXITCODE -ne 0) { Write-Host "Installing the requirements failed. The messages above say which package."; exit 1 }

Write-Host ""
Write-Host "Python packages are installed in .venv."
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Host "Ollama is not installed. Get it from https://ollama.com/download, then run: ollama pull qwen2.5:7b"
} else {
    $models = (& ollama list 2>$null) -join "`n"
    if ($models -notmatch "qwen2\.5:7b") {
        Write-Host "The model this was measured with is not installed. Run: ollama pull qwen2.5:7b"
    }
}
Write-Host ""
Write-Host "Start it from this folder:   .venv\Scripts\python.exe main.py"
Write-Host "Then type:   grant C:\path\to\the\folder\you\want\it\to\work\in"
