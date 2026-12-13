param(
    [int]$Port = 8000,
    [string]$HostAddress = "0.0.0.0"
)

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$lanIps = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object {
        $_.IPAddress -ne "127.0.0.1" -and
        $_.IPAddress -notlike "169.254.*" -and
        $_.AddressState -eq "Preferred"
    } |
    Select-Object -ExpandProperty IPAddress -Unique

Write-Host ""
Write-Host "Sawari Surakshya Server Starting..." -ForegroundColor Green
Write-Host "  Local PC:      http://127.0.0.1:$Port/rider" -ForegroundColor Cyan
foreach ($ip in $lanIps) {
    Write-Host "  Mobile Phone:  http://${ip}:$Port/rider  (same Wi-Fi / Hotspot)" -ForegroundColor Yellow
}
Write-Host ""

python -m uvicorn server:app --app-dir nepal_weather_app --host $HostAddress --port $Port
