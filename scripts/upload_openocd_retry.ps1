param(
  [Parameter(Mandatory = $true)][string]$OpenOcdExe,
  [Parameter(Mandatory = $true)][string]$OpenOcdScriptsDir,
  [Parameter(Mandatory = $true)][string]$FirmwarePath,
  [Parameter(Mandatory = $true)][string]$DapSerial
)

$ErrorActionPreference = "Stop"

function Invoke-OpenOcd([int]$SpeedKHz) {
  $args = @(
    "-s", $OpenOcdScriptsDir,
    "-f", "interface/cmsis-dap.cfg",
    "-f", "target/stm32f4x.cfg",
    "-c", "cmsis_dap_serial $DapSerial",
    "-c", "adapter speed $SpeedKHz",
    "-c", "program {$FirmwarePath} 0x08000000 verify reset exit"
  )

  & $OpenOcdExe @args
  return $LASTEXITCODE
}

function Kill-StrayOpenOcd() {
  Get-Process -Name "openocd" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
}

Write-Host "OpenOCD upload (CMSIS-DAP serial=$DapSerial) -> $FirmwarePath"

$speeds = @(500, 200, 100)
$maxAttempts = 8

for ($attempt = 1; $attempt -le $maxAttempts; $attempt++) {
  Kill-StrayOpenOcd
  Start-Sleep -Milliseconds 200

  $speed = $speeds[($attempt - 1) % $speeds.Count]
  Write-Host ("Attempt {0}/{1} at {2} kHz..." -f $attempt, $maxAttempts, $speed)

  try {
    $code = Invoke-OpenOcd -SpeedKHz $speed
    if ($code -eq 0) {
      Write-Host "Upload OK."
      exit 0
    }
  } catch {
    Write-Host ("Upload attempt failed: {0}" -f $_.Exception.Message)
  }

  Write-Host "Retry hint: if it keeps failing, replug the DAPLink USB and try again."
  Start-Sleep -Seconds 1
}

Write-Host "Upload failed after retries."
exit 1
