param(
    [string]$LocalArchive = "G:\cctv_nsw_aws\data\archive",
    [string]$Bucket = "nsw-cam-archive-a604bb740ef148ed08e8284e80",
    [string]$Prefix = "archive",
    [string]$Region = "ap-southeast-2",
    [int]$IntervalSeconds = 86400,
    [switch]$Once
)

$ErrorActionPreference = "Continue"
$s3Uri = "s3://$Bucket/$Prefix"
$logFile = Join-Path (Split-Path $LocalArchive -Parent) "s3_sync.log"

function Sync-Pass {
    $ts = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    Add-Content -Path $logFile -Value "[$ts] Starting push-only sync (Local -> S3, $0 egress): $LocalArchive -> $s3Uri"

    # Push ONLY files missing from S3 (no --delete, no S3 -> local download)
    aws s3 sync $LocalArchive $s3Uri --region $Region --only-show-errors 2>&1 | Add-Content -Path $logFile

    $doneTs = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    Add-Content -Path $logFile -Value "[$doneTs] Push-only sync pass complete."
}

if ($Once) {
    Sync-Pass
    exit 0
}

Write-Host "Starting continuous push-only S3 sync ($LocalArchive -> $s3Uri, $0 egress) every ${IntervalSeconds}s..."
while ($true) {
    Sync-Pass
    Start-Sleep -Seconds $IntervalSeconds
}
