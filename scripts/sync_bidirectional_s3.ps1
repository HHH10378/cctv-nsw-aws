param(
    [string]$LocalArchive = "G:\cctv_nsw_aws\data\archive",
    [string]$Bucket = "nsw-cam-archive-a604bb740ef148ed08e8284e80",
    [string]$Prefix = "archive",
    [string]$Region = "ap-southeast-2",
    [int]$IntervalSeconds = 300,
    [switch]$Once
)

$ErrorActionPreference = "Continue"
$s3Uri = "s3://$Bucket/$Prefix"
$logFile = Join-Path (Split-Path $LocalArchive -Parent) "s3_sync.log"

function Sync-Pass {
    $ts = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    Add-Content -Path $logFile -Value "[$ts] Starting two-way sync: $LocalArchive <-> $s3Uri"

    # 1. Push local -> S3 (no --delete, so cloud-only frames are preserved)
    aws s3 sync $LocalArchive $s3Uri --region $Region --only-show-errors 2>&1 | Add-Content -Path $logFile

    # 2. Pull S3 -> local (skip Glacier Deep Archive objects if any; Standard objects download cleanly)
    aws s3 sync $s3Uri $LocalArchive --region $Region --only-show-errors --ignore-glacier-warnings 2>&1 | Add-Content -Path $logFile

    $doneTs = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    Add-Content -Path $logFile -Value "[$doneTs] Sync pass complete."
}

if ($Once) {
    Sync-Pass
    exit 0
}

Write-Host "Starting continuous two-way S3 sync ($LocalArchive <-> $s3Uri) every ${IntervalSeconds}s..."
while ($true) {
    Sync-Pass
    Start-Sleep -Seconds $IntervalSeconds
}
