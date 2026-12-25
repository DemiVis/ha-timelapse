<#
Local Docker test for the add-on (Docker Desktop on Windows).

  powershell -ExecutionPolicy Bypass -File .\test.ps1 -Mode selftest
  powershell -ExecutionPolicy Bypass -File .\test.ps1 -Mode run       (Ctrl+C to stop)
  powershell -ExecutionPolicy Bypass -File .\test.ps1 -Mode purge     (removes the test entities from HA)
  powershell -ExecutionPolicy Bypass -File .\test.ps1 -Mode bitratetest (10 min capture, then the same
                                       frames encoded at 15/20/30/40/60 Mbps caps, for comparing quality)

Your options file (camera IPs/passwords, MQTT login) stays where it is and is
mounted read-only. Everything the test produces goes to .\test_output\ next to
this script: media (videos, frames, self-test report), config (jobs.yaml),
data (state), and *.log files.
#>
param(
    [ValidateSet("selftest", "run", "purge", "bitratetest")]
    [string]$Mode = "selftest",
    [string]$Options = "$HOME\timelapse-test\options.yaml",
    [switch]$NoBuild
)

$ErrorActionPreference = "Stop"
$here = $PSScriptRoot
$out = Join-Path $here "test_output"
$image = "addon-local-test"

if (-not (Test-Path $Options)) {
    Write-Error "Options file not found: $Options  (use -Options <path>)"
}
foreach ($d in "media", "config", "data") { New-Item -ItemType Directory -Force -Path (Join-Path $out $d) | Out-Null }

if (-not $NoBuild) {
    Write-Host "Building image..." -ForegroundColor Cyan
    docker build -t $image (Join-Path $here "addon")
    if ($LASTEXITCODE -ne 0) { Write-Error "docker build failed" }
}

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$log = Join-Path $out "$Mode-$stamp.log"
$name = "addon-local-test-$Mode"
docker rm -f $name 2>$null | Out-Null

$dockerArgs = @(
    "run", "--rm", "--name", $name,
    "-e", "APP_TEST_MODE=1",
    "-e", "APP_OPTIONS=/options/options.yaml",
    "-e", "TZ=America/Los_Angeles",
    "-v", "${Options}:/options/options.yaml:ro",
    "-v", "$(Join-Path $out 'media'):/media",
    "-v", "$(Join-Path $out 'config'):/config",
    "-v", "$(Join-Path $out 'data'):/data",
    "-p", "8099:8099",
    $image, $Mode
)

Write-Host "Running '$Mode'. Log: $log" -ForegroundColor Cyan
if ($Mode -eq "run") {
    Write-Host "Schedule page: http://localhost:8099" -ForegroundColor Yellow
    Write-Host "Press Ctrl+C to stop (running jobs are suspended cleanly)." -ForegroundColor Yellow
}
# The app logs to stderr; don't let PowerShell treat that as an error.
$ErrorActionPreference = "Continue"
# Write the log as UTF-8 (Tee-Object in Windows PowerShell 5.1 would write UTF-16).
docker @dockerArgs 2>&1 | ForEach-Object {
    $line = "$_"
    Write-Host $line
    Add-Content -LiteralPath $log -Value $line -Encoding UTF8
}
Write-Host "Done. Output in $out" -ForegroundColor Green
