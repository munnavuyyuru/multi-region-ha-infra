#!/bin/bash
set -uo pipefail

# DR drill data generator - Mumbai PostgreSQL primary
AWS_REGION="ap-south-1"
BASELINE_COUNT=25
TERRAFORM_DIR="../terraform"

DB_NAME="haapp"
DB_USER="haadmin"
DB_PORT="5432"
SSM_PARAM="/multi-region-ha/database/password"

PSQL="/c/Program Files/PostgreSQL/18/bin/psql.exe"

mkdir -p results
WRITE_LOG="results/drill_write_log_$(date -u +%Y%m%d-%H%M%S).csv"

echo "seq,attempt_timestamp_utc,ack_timestamp_utc,note_id,status,content" > "$WRITE_LOG"

echo "=== DR Drill Data Seeding ==="

# Get endpoint from Terraform
cd "$TERRAFORM_DIR" || exit 1
PRIMARY_DB_ENDPOINT=$(terraform output -raw primary_db_endpoint 2>/dev/null)
cd - >/dev/null || exit 1

if [[ -z "$PRIMARY_DB_ENDPOINT" || "$PRIMARY_DB_ENDPOINT" == "null" ]]; then
    echo "ERROR: Primary DB endpoint unavailable."
    exit 1
fi

# Retrieve password
DB_PASSWORD=$(aws ssm get-parameter \
    --name "$SSM_PARAM" \
    --region "$AWS_REGION" \
    --with-decryption \
    --query "Parameter.Value" \
    --output text) || exit 1

if [[ -z "$DB_PASSWORD" || "$DB_PASSWORD" == "None" ]]; then
    echo "ERROR: Could not retrieve database password."
    exit 1
fi

export PGPASSWORD="$DB_PASSWORD"
unset DB_PASSWORD

# Use libpq environment variables, not a password-bearing URL
export PGHOST="$PRIMARY_DB_ENDPOINT"
export PGPORT="$DB_PORT"
export PGDATABASE="$DB_NAME"
export PGUSER="$DB_USER"
export PGSSLMODE="require"

if ! "$PSQL" -X -v ON_ERROR_STOP=1 -c "SELECT 1;" >/dev/null; then
    echo "ERROR: Cannot connect to Mumbai primary."
    exit 1
fi

echo "Connected to Mumbai primary."

RUN_ID="DR-$(date -u +%Y%m%dT%H%M%SZ)"

# Verify this is a writable primary
ROLE=$("$PSQL" -X -At -c "SELECT pg_is_in_recovery();") || exit 1

if [[ "$ROLE" != "f" ]]; then
    echo "ERROR: Database is a replica. Refusing to seed."
    exit 1
fi

echo "=== Phase 1: Baseline records ==="

for i in $(seq 1 "$BASELINE_COUNT"); do
    SEQ=$(printf "%03d" "$i")
    CONTENT="${RUN_ID}-BASELINE-${SEQ}"

    ATTEMPT=$(date -u +"%Y-%m-%dT%H:%M:%S.%3NZ")

    RESULT=$("$PSQL" -X -v ON_ERROR_STOP=1 -At \
        -c "INSERT INTO notes (content) VALUES ('$CONTENT') RETURNING id;" 2>&1)
    RC=$?

    if [[ $RC -eq 0 ]]; then
        ID=$(echo "$RESULT" | tail -n 1 | tr -d "[:space:]")
        ACK=$(date -u +"%Y-%m-%dT%H:%M:%S.%3NZ")
        printf "%s,%s,%s,%s,success,%s\n" \
            "$i" "$ATTEMPT" "$ACK" "$ID" "$CONTENT" >> "$WRITE_LOG"
        echo "Baseline $i/$BASELINE_COUNT inserted: ID=$ID"
    else
        ACK=$(date -u +"%Y-%m-%dT%H:%M:%S.%3NZ")
        printf "%s,%s,%s,,failed,%s\n" \
            "$i" "$ATTEMPT" "$ACK" "$CONTENT" >> "$WRITE_LOG"
        echo "ERROR: Baseline insert $i failed: $RESULT"
        exit 1
    fi
done

echo "=== Phase 2: Continuous writes every 2 seconds ==="
echo "CSV log: $WRITE_LOG"
echo "Press Ctrl+C to stop."

SEQ=$BASELINE_COUNT

trap "echo \"\"; echo \"Stopped. Log preserved at: $WRITE_LOG\"; unset PGPASSWORD; exit 0" INT TERM

while true; do
    SEQ=$((SEQ + 1))
    CONTENT="${RUN_ID}-CONTINUOUS-${SEQ}"
    ATTEMPT=$(date -u +"%Y-%m-%dT%H:%M:%S.%3NZ")

    RESULT=$("$PSQL" -X -v ON_ERROR_STOP=1 -At \
        -c "INSERT INTO notes (content) VALUES ('$CONTENT') RETURNING id;" 2>&1)
    RC=$?

    ACK=$(date -u +"%Y-%m-%dT%H:%M:%S.%3NZ")

    if [[ $RC -eq 0 ]]; then
        ID=$(echo "$RESULT" | tail -n 1 | tr -d "[:space:]")
        printf "%s,%s,%s,%s,success,%s\n" \
            "$SEQ" "$ATTEMPT" "$ACK" "$ID" "$CONTENT" >> "$WRITE_LOG"
        echo "[$ACK] Write $SEQ acknowledged: ID=$ID"
    else
        printf "%s,%s,%s,,failed,%s\n" \
            "$SEQ" "$ATTEMPT" "$ACK" "$CONTENT" >> "$WRITE_LOG"
        echo "[$ACK] Write $SEQ failed: $RESULT"
    fi

    sleep 2
done
