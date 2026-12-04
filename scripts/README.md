# Multi-region HA: seed and verify test data

These scripts use the existing Flask API in `application/app.py`. They do not connect directly to private RDS endpoints and require only Python 3 (standard library; no pip packages).

## Important
- The AWS infrastructure is currently destroyed. Deploy it successfully before running these scripts.
- The scripts insert synthetic records into the database. They do not delete existing notes.
- Run the seed script against the Mumbai ALB only.
- Run the verification script against the Singapore ALB while Singapore is still a read-only RDS replica.
- Keep `results/seed-manifest.csv` and `results/replication-verification.json`; they are drill evidence.
- Do not run the DR promotion until verification reports every seed record present.
- Use the same AWS account/profile as your Terraform deployment.

## 1. Deploy infrastructure first

In Git Bash, from the project root:

```bash
export AWS_PROFILE=ha-project
aws sso login --profile "$AWS_PROFILE"
aws sts get-caller-identity

cd terraform
terraform init
terraform plan
terraform apply
```

Review the plan carefully before approving `terraform apply`. If you do not use AWS SSO or the `ha-project` profile, omit the profile commands and use your normal AWS CLI credentials.

The Terraform backend in this project is an S3 backend in `ap-south-1`. Do not delete that bucket or its state. If Terraform reports that the backend bucket does not exist, stop and restore/recreate the backend using the project's `bootstrap/` configuration before proceeding; do not change backend settings casually.

After apply:

```bash
terraform output -raw primary_alb_dns_name
terraform output -raw dr_alb_dns_name
```

Keep these two DNS names.

## 2. Install/check Python

In Git Bash:

```bash
python --version
```

Python 3.9+ is recommended. No additional Python packages are required.

## 3. Seed 25 records in Mumbai

From the project root, set the URL using the actual output:

```bash
export PRIMARY_URL="http://PASTE_PRIMARY_ALB_DNS_HERE"
python scripts/seed_primary.py --url "$PRIMARY_URL" --count 25
```

The script checks that:
- the application reports region `ap-south-1`;
- the database is connected;
- PostgreSQL is not a read replica;
- the primary app is not in read-only mode.

It then inserts 25 uniquely tagged synthetic notes and saves their IDs/content/timestamps to `results/seed-manifest.csv`. If the script stops partway through, the successful inserts are still recorded in the manifest. Do not blindly rerun: it will create a new batch. Inspect the manifest first.

## 4. Verify all 25 records replicated to Singapore

```bash
export DR_URL="http://PASTE_DR_ALB_DNS_HERE"
python scripts/verify_replication.py --url "$DR_URL"
```

Expected result:

```text
Singapore replica check: 25/25 seed records found.
SUCCESS: all seed records are visible in Singapore.
```

If it reports missing records, wait briefly and rerun the verification command. Do not promote the replica yet.

## 5. Preserve evidence

```bash
mkdir -p results/dr-drill
cp results/seed-manifest.csv results/dr-drill/
cp results/replication-verification.json results/dr-drill/
```

These are baseline seed records. For a meaningful RPO measurement, the later drill must also run a continuous, timestamped write workload and log every acknowledged primary write up to the failure. The 25 seed records alone do not establish RPO.

## Notes
- ALB DNS is normally HTTP in this project's configuration; the script uses the URL exactly as provided.
- Do not put database passwords in these scripts or command lines. The app retrieves the password from SSM Parameter Store using its instance role.
- The API currently has no authentication. Use it only during this controlled test, do not expose it as a public production API, and do not send sensitive data.
