#!/bin/bash
# HISTORICAL ARCHIVE — do not run against the current infrastructure.
# This is the December 5, 2026 two-phase script from the old drill design.
set -euo pipefail

# DR Drill Data Seeding Script
# Phase 1: Seed 25 baseline records
# Phase 2: Continuous write every 2 seconds with timestamp (for RPO measurement)
# Run with: ./scripts/seed_primary.sh

# Fixed configuration (matches your Terraform)
AWS_REGION="ap-south-1"
BASELINE_COUNT=25
TERRAFORM_DIR="../terraform"

DB_NAME="haapp"
DB_USER="haadmin"
DB_PORT="5432"
SSM_PARAM="/multi-region-ha/database/password"

# Use full path to psql (Windows PostgreSQL 18)
PSQL="/c/Program Files/PostgreSQL/18/bin/psql.exe"

# Local write log for RPO calculation
WRITE_LOG="drill_write_log_$(date -u +%Y%m%d-%H%M%S).csv"

echo "=== DR Drill Data Seeding ==="
echo "Region: $AWS_REGION (Mumbai primary)"
echo "Baseline records: $BASELINE_COUNT"
echo "Write log: $WRITE_LOG"
echo ""

# Get primary DB endpoint from Terraform output
echo "Fetching primary DB endpoint from Terraform..."
cd "$TERRAFORM_DIR"
PRIMARY_DB_ENDPOINT=$(terraform output -raw primary_db_endpoint 2>/dev/null)

if [[ -z "$PRIMARY_DB_ENDPOINT" || "$PRIMARY_DB_ENDPOINT" == "null" ]]; then
    echo "ERROR: Could not get primary_db_endpoint from Terraform output"
    echo "Run this from project root: ./scripts/seed_primary.sh"
    exit 1
fi
echo "Primary DB Endpoint: $PRIMARY_DB_ENDPOINT"
cd - > /dev/null

# Get password from SSM
echo "Fetching password from SSM..."
DB_PASSWORD=$(aws ssm get-parameter \
    --name "$SSM_PARAM" \
    --region "$AWS_REGION" \
    --with-decryption \
    --query "Parameter.Value" \
    --output text 2>/dev/null)

if [[ -z "$DB_PASSWORD" || "$DB_PASSWORD" == "None" ]]; then
    echo "ERROR: Failed to retrieve password from SSM"
    exit 1
fi
echo "Password retrieved successfully"

# Build connection string
CONN_STRING="postgresql://${DB_USER}:${DB_PASSWORD}@${PRIMARY_DB_ENDPOINT}:${DB_PORT}/${DB_NAME}?sslmode=require"

# Test connection
echo "Testing database connection..."
if ! "$PSQL" "$CONN_STRING" -c "SELECT 1;" >/dev/null 2>&1; then
    echo "ERROR: Cannot connect to database"
    exit 1
fi
echo "Connection successful"

# Create CSV header for write log
echo "seq,timestamp,note_id,status" > "$WRITE_LOG"

# ============================================
# PHASE 1: Seed 25 baseline records
# ============================================
SEED_TIMESTAMP=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
SEED_BATCH_ID=$(date -u +"%Y%m%d-%H%M%S")

echo ""
echo "=== Phase 1: Seeding $BASELINE_COUNT baseline records (batch: $SEED_BATCH_ID) ==="

INSERT_SQL=""
for i in $(seq 1 $BASELINE_COUNT); do
    RECORD_NUM=$(printf "%03d" $i)
    CONTENT="drill-baseline-${SEED_BATCH_ID}-${RECORD_NUM}-${SEED_TIMESTAMP}"
    INSERT_SQL="${INSERT_SQL}INSERT INTO notes (content) VALUES ('${CONTENT}');"
done

# Execute all inserts in a single transaction
"$PSQL" "$CONN_STRING" -c "BEGIN; ${INSERT_SQL} COMMIT;"

if [[ $? -eq 0 ]]; then
    echo "Baseline seeding complete: $BASELINE_COUNT records"
    
    # Log baseline to write log
    for i in $(seq 1 $BASELINE_COUNT); do
        TS=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
        echo "baseline-${i},${TS},pending,success" >> "$WRITE_LOG"
    done
    
    # Verify insertion
    echo "Verifying baseline..."
    "$PSQL" "$CONN_STRING" -c "
        SELECT 
            count(*) as total_seeded,
            min(id) as first_id,
            max(id) as last_id
        FROM notes 
        WHERE content LIKE 'drill-baseline-${SEED_BATCH_ID}-%';
    "
else
    echo "ERROR: Baseline seeding failed"
    exit 1
fi

# ============================================
# PHASE 2: Continuous write every 2 seconds
# ============================================
echo ""
echo "=== Phase 2: Continuous write (every 2 seconds) ==="
echo "Press Ctrl+C to stop and measure RPO/RTO"
echo "Write log: $WRITE_LOG"
echo ""

SEQ=$BASELINE_COUNT
trap 'echo ""; echo "Stopped. Write log saved to: $WRITE_LOG"; exit 0' INT TERM

while true; do
    SEQ=$((SEQ + 1))
    TS=$(date -u +"%Y-%m-%dT%H:%M:%S.%3NZ")
    CONTENT="drill-continuous-${SEQ}-${TS}"
    
    # Insert and capture returned ID
    RESULT=$("$PSQL" "$CONN_STRING" -t -c "INSERT INTO notes (content) VALUES ('${CONTENT}') RETURNING id;" 2>&1)
    EXIT_CODE=$?
    
    if [[ $EXIT_CODE -eq 0 ]]; then
        NOTE_ID=$(echo "$RESULT" | tr -d ' ')
        echo "${SEQ},${TS},${NOTE_ID},success" >> "$WRITE_LOG"
        echo "[$(date -u +%H:%M:%S)] Write #${SEQ}: ID=${NOTE_ID} ✓"
    else
        echo "${SEQ},${TS},,failed" >> "$WRITE_LOG"
        echo "[$(date -u +%H:%M:%S)] Write #${SEQ}: FAILED ✗"
    fi
    
    sleep 2
done
