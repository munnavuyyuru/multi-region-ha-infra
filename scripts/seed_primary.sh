#!/bin/bash
set -euo pipefail

# Fully self-contained DR drill data seeding script
# Runs with: ./scripts/seed_primary.sh
# No arguments needed - reads everything from Terraform config

# Fixed configuration (matches your Terraform)
AWS_REGION="ap-south-1"
RECORD_COUNT=25
TERRAFORM_DIR="../terraform"

DB_NAME="haapp"
DB_USER="haadmin"
DB_PORT="5432"
SSM_PARAM="/multi-region-ha/database/password"

# Use full path to psql (Windows PostgreSQL 18)
PSQL="/c/Program Files/PostgreSQL/18/bin/psql.exe"

echo "=== DR Drill Data Seeding ==="
echo "Region: $AWS_REGION (Mumbai primary)"
echo "Records to insert: $RECORD_COUNT"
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

# Test connection with specific database existence check
echo "Testing database connection..."
if ! "$PSQL" "$CONN_STRING" -c "SELECT 1;" >/dev/null 2>&1; then
    echo "ERROR: Cannot connect to database"
    
    # Try to diagnose: check if database exists
    echo "Diagnosing connection issue..."
    # Try connecting to default "postgres" database to check if target DB exists
    DIAG_CONN_STRING="postgresql://${DB_USER}:${DB_PASSWORD}@${PRIMARY_DB_ENDPOINT}:${DB_PORT}/postgres?sslmode=require"
    if "$PSQL" "$DIAG_CONN_STRING" -c "SELECT 1 FROM pg_database WHERE datname = \"${DB_NAME}\";" >/dev/null 2>&1; then
        EXISTS=$("$PSQL" "$DIAG_CONN_STRING" -t -c "SELECT 1 FROM pg_database WHERE datname = \"${DB_NAME}\";" 2>/dev/null | tr -d " ")
        if [[ "$EXISTS" == "1" ]]; then
            echo "  Database \"${DB_NAME}\" exists — check credentials or SSL config"
        else
            echo "  Database \"${DB_NAME}\" DOES NOT EXIST on primary"
            echo "  Run Terraform apply to create RDS database, or check RDS console"
        fi
    else
        echo "  Cannot reach RDS instance — check security groups, VPC, or endpoint"
    fi
    exit 1
fi
echo "Connection successful"

# Create timestamp for this seeding run
SEED_TIMESTAMP=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
SEED_BATCH_ID=$(date -u +"%Y%m%d-%H%M%S")

echo ""
echo "Seeding $RECORD_COUNT records (batch: $SEED_BATCH_ID)..."

# Generate and execute INSERT statements
INSERT_SQL=""
for i in $(seq 1 $RECORD_COUNT); do
    RECORD_NUM=$(printf "%03d" $i)
    CONTENT="drill-seed-${SEED_BATCH_ID}-${RECORD_NUM}-${SEED_TIMESTAMP}"
    INSERT_SQL="${INSERT_SQL}INSERT INTO notes (content) VALUES (\"${CONTENT}\");"
done

# Execute all inserts in a single transaction
"$PSQL" "$CONN_STRING" -c "BEGIN; ${INSERT_SQL} COMMIT;"

if [[ $? -eq 0 ]]; then
    echo ""
    echo "=== Seeding Complete ==="
    echo "Inserted $RECORD_COUNT records with batch ID: $SEED_BATCH_ID"
    echo "Timestamp: $SEED_TIMESTAMP"
    echo "Primary Endpoint: $PRIMARY_DB_ENDPOINT"
    
    # Verify insertion
    echo ""
    echo "Verifying..."
    "$PSQL" "$CONN_STRING" -c "
        SELECT 
            count(*) as total_seeded,
            min(id) as first_id,
            max(id) as last_id,
            min(created_at) as first_created,
            max(created_at) as last_created
        FROM notes 
        WHERE content LIKE \"drill-seed-${SEED_BATCH_ID}-%\";
    "
else
    echo "ERROR: Seeding failed"
    exit 1
fi

echo ""
echo "=== Next Steps ==="
echo "1. Wait for replication to Singapore (check replica lag)"
echo "2. Get DR endpoint: terraform -chdir=../terraform output -raw dr_db_endpoint"
echo "3. Verify replication: psql \"postgresql://...@<DR_ENDPOINT>/haapp?sslmode=require\" -c \"SELECT count(*) FROM notes WHERE content LIKE \"drill-seed-${SEED_BATCH_ID}-%\";\""
echo "3. Record last replicated ID for RPO calculation"
echo ""
echo "Batch ID for tracking: $SEED_BATCH_ID"
