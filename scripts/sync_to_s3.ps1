param(
    [string]$Archive = "data/archive",
    [string]$Bucket = "nsw-cam-archive-a604bb740ef148ed08e8284e80",
    [string]$Prefix = "archive"
)

Write-Host "Syncing $Archive -> s3://$Bucket/$Prefix/ ..."
aws s3 sync $Archive "s3://$Bucket/$Prefix/" --region ap-southeast-2
Write-Host "Done."
