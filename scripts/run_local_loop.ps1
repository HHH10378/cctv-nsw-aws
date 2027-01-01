param(
    [string]$Cameras = "data/pilot_20.json",
    [string]$Archive = "data/archive",
    [int]$IntervalSeconds = 300,
    [double]$Rps = 2.0
)

$env:PYTHONPATH = "src"
Write-Host "Starting local collector loop: cameras=$Cameras interval=${IntervalSeconds}s rps=$Rps"
Write-Host "Press Ctrl+C to stop."

while ($true) {
    $start = Get-Date
    $ts = $start.ToString("yyyy-MM-dd HH:mm:ss")
    Write-Host "[$ts] Running pass..."
    python -m nsw_cam_archive collect --cameras $Cameras --archive $Archive --once --rps $Rps
    python -m nsw_cam_archive verify --archive $Archive --latest
    $elapsed = [int][Math]::Floor(((Get-Date) - $start).TotalSeconds)
    $sleepFor = [Math]::Max(1, $IntervalSeconds - $elapsed)
    Write-Host "Pass took ${elapsed}s; sleeping ${sleepFor}s to maintain ${IntervalSeconds}s cadence."
    Start-Sleep -Seconds $sleepFor
}
