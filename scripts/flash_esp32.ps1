param(
  [string]$Port = ""
)

$ArduinoCli = "C:\Program Files\Arduino CLI\arduino-cli.exe"
$Fqbn = "esp32:esp32:esp32s3:CDCOnBoot=cdc,PSRAM=enabled"
$Sketch = Join-Path $PSScriptRoot "..\firmware\nepal_weather_s3"

if (-not $Port) {
  $boardJson = & $ArduinoCli board list --format json | ConvertFrom-Json
  foreach ($p in $boardJson.detected_ports) {
    if ($p.port.address) {
      $Port = $p.port.address
      break
    }
  }
}

if (-not $Port) {
  $Port = "COM3"
  Write-Host "No board auto-detected; defaulting to $Port" -ForegroundColor Yellow
}

Write-Host "Compiling firmware for $Fqbn ..." -ForegroundColor Cyan
& $ArduinoCli compile --fqbn $Fqbn $Sketch
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Uploading firmware to $Port ..." -ForegroundColor Cyan
& $ArduinoCli upload -p $Port --fqbn $Fqbn $Sketch
exit $LASTEXITCODE
