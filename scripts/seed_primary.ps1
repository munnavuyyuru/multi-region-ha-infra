#!/usr/bin/env pwsh
<#
.SYNOPSIS
    DR Drill Data Seeding Script for Mumbai Primary
    Phase 1: 25 baseline records
    Phase 2: Continuous writes every 2 seconds with proper timestamps
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# Configuration
$AWS_REGION = "ap-south-1"
$BASELINE_COUNT = 25
$TERRAFORM_DIR = "..\terraform"

$DB_NAME = "haapp"
$DB_USER = "haadmin"
$DB_PORT = 5432
$SSM_PARAM = "/multi-region-ha/database/password"

$PSQL = "C:\Program Files\PostgreSQL\18\bin\psql.exe"

$RESULTS_DIR = "..\results"
if (-not (Test-Path $RESULTS_DIR)) {
    New-Item -ItemType Directory -Path $RESULTS_DIR | Out-Null
}

$WRITE_LOG = Join-Path $RESULTS_DIR "drill_write_log_$(Get-Date -Format "yyyyMMdd-HHmmss").csv"

# CSV header
"seq,attempt_timestamp_utc,ack_timestamp_utc,note_id,status,content" | Set-Content -Path $WRITE_LOG -Encoding UTF8

Write-Host "=== DR Drill Data Seeding ===" -ForegroundColor Cyan
Write-Host "Region: $AWS_REGION (Mumbai primary)"
Write-Host "Baseline records: $BASELINE_COUNT"
Write-Host "Write log: $WRITE_LOG"
Write-Host ""

# Get primary DB endpoint from Terraform output
Write-Host "Fetching primary DB endpoint from Terraform..." -ForegroundColor Yellow
Push-Location $TERRAFORM_DIR
$PRIMARY_DB_ENDPOINT = terraform output -raw primary_db_endpoint 2>$null
Pop-Location

if (-not $PRIMARY_DB_ENDPOINT -or $PRIMARY_DB_ENDPOINT -eq "null") {
    Write-Error "ERROR: Could not get primary_db_endpoint from Terraform output"
    exit 1
}
Write-Host "Primary DB Endpoint: $PRIMARY_DB_ENDPOINT"

# Get password from SSM
Write-Host "Fetching password from SSM..." -ForegroundColor Yellow
$DB_PASSWORD = aws ssm get-parameter `
    --name $SSM_PARAM `
    --region $AWS_REGION `
    --with-decryption `
    --query "Parameter.Value" `
    --output text 2>$null

if (-not $DB_PASSWORD -or $DB_PASSWORD -eq "None") {
    Write-Error "ERROR: Failed to retrieve password from SSM"
    exit 1
}
Write-Host "Password retrieved successfully" -ForegroundColor Green

# Build connection string
$CONN_STRING = "postgresql://${DB_USER}:${DB_PASSWORD}@${PRIMARY_DB_ENDPOINT}:${DB_PORT}/${DB_NAME}?sslmode=require"

# Test connection
Write-Host "Testing database connection..." -ForegroundColor Yellow
try {
    & $PSQL $CONN_STRING -c "SELECT 1;" | Out-Null
    Write-Host "Connection successful" -ForegroundColor Green
}
catch {
    Write-Error "ERROR: Cannot connect to database"
    exit 1
}

# Create timestamp for this seeding run
$SEED_TIMESTAMP = Get-Date -Format "yyyy-MM-ddTHH:mm:ssZ"
$SEED_BATCH_ID = Get-Date -Format "yyyyMMdd-HHmmss"
$RUN_ID = "DR-${SEED_BATCH_ID}"

Write-Host ""
Write-Host "=== Phase 1: Seeding $BASELINE_COUNT baseline records (batch: $SEED_BATCH_ID) ===" -ForegroundColor Cyan

for ($i = 1; $i -le $BASELINE_COUNT; $i++) {
    $SEQ = $i.ToString("D3")
    $CONTENT = "${RUN_ID}-BASELINE-${SEQ}"

    $ATTEMPT = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")

    try {
        $RESULT = & $PSQL $CONN_STRING -X -v ON_ERROR_STOP=1 -At `
            -c "INSERT INTO notes (content) VALUES ('$CONTENT') RETURNING id;" 2>&1
        $RC = $LASTEXITCODE

        if ($RC -eq 0) {
            $ID = ($RESULT | Select-Object -Last 1).Trim()
            $ACK = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
            "$i,$ATTEMPT,$ACK,$ID,success,$CONTENT" | Add-Content -Path $WRITE_LOG -Encoding UTF8
            Write-Host "Baseline $i/$BASELINE_COUNT inserted: ID=$ID" -ForegroundColor Green
        }
        else {
            $ACK = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
            "$i,$ATTEMPT,$ACK,,failed,$CONTENT" | Add-Content -Path $WRITE_LOG -Encoding UTF8
            Write-Error "ERROR: Baseline insert $i failed: $RESULT"
            exit 1
        }
    }
    catch {
        $ACK = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
        "$i,$ATTEMPT,$ACK,,failed,$CONTENT" | Add-Content -Path $WRITE_LOG -Encoding UTF8
        Write-Error "ERROR: Baseline insert $i failed: $_"
        exit 1
    }
}

Write-Host ""
Write-Host "=== Phase 2: Continuous writes every 2 seconds ===" -ForegroundColor Cyan
Write-Host "CSV log: $WRITE_LOG"
Write-Host "Press Ctrl+C to stop"
Write-Host ""

$SEQ = $BASELINE_COUNT

try {
    while ($true) {
        $SEQ++
        $CONTENT = "${RUN_ID}-CONTINUOUS-${SEQ}"
        $ATTEMPT = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")

        try {
            $RESULT = & $PSQL $CONN_STRING -X -v ON_ERROR_STOP=1 -At `
                -c "INSERT INTO notes (content) VALUES ('$CONTENT') RETURNING id;" 2>&1
            $RC = $LASTEXITCODE

            $ACK = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")

            if ($RC -eq 0) {
                $ID = ($RESULT | Select-Object -Last 1).Trim()
                "$SEQ,$ATTEMPT,$ACK,$ID,success,$CONTENT" | Add-Content -Path $WRITE_LOG -Encoding UTF8
                Write-Host "[$ACK] Write $SEQ acknowledged: ID=$ID" -ForegroundColor Green
            }
            else {
                "$SEQ,$ATTEMPT,$ACK,,failed,$CONTENT" | Add-Content -Path $WRITE_LOG -Encoding UTF8
                Write-Warning "[$ACK] Write $SEQ failed: $RESULT"
            }
        }
        catch {
            $ACK = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
            "$SEQ,$ATTEMPT,$ACK,,failed,$CONTENT" | Add-Content -Path $WRITE_LOG -Encoding UTF8
            Write-Warning "[$ACK] Write $SEQ failed: $_"
        }

        Start-Sleep -Seconds 2
    }
}
finally {
    Write-Host ""
    Write-Host "Stopped. Write log saved to: $WRITE_LOG" -ForegroundColor Yellow
}
