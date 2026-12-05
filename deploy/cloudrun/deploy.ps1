# Deploy (or redeploy) the public demo to Cloud Run. Run from the repository root:
#   powershell -ExecutionPolicy Bypass -File deploy\cloudrun\deploy.ps1
# Fill in the values below first. See deploy\cloudrun\README.md for the one-time setup.

$Project   = "index-search-demo-jjv"              # GCP project id
$Region    = "us-central1"                         # free-tier region
$Service   = "index-search-demo"
$Bucket    = "$Project-data"                       # Cloud Storage bucket for DATA_DIR
$SiteKey   = "0x4AAAAAAGbxhYpq2Lub0lQ7"            # Turnstile site key (public)
$PublicHost = "demo.jjverschueren.com"
$ExampleUrl = "https://jjverschueren.com/projects/index-search/"
$SmartModel = "gemini-4-hydrogen"                  # same values as your local .env
$FastModel  = ""

$ServiceAccount = "$Service@$Project.iam.gserviceaccount.com"

$EnvVars = @(
  "PUBLIC_MODE=true",
  "PUBLIC_HOST=$PublicHost",
  "PUBLIC_EXAMPLE_URL=$ExampleUrl",
  "TURNSTILE_SITE_KEY=$SiteKey",
  "DATA_DIR=/data",
  "MODEL_PROVIDER=gemini",
  "GEMINI_MODEL=$SmartModel",
  "GEMINI_FAST_MODEL=$FastModel",
  "DEMO_DAILY_USD=4.00",
  "DEMO_MONTHLY_USD=20.00"
  # Limits (defaults shown; uncomment to change without touching the code):
  # "DEMO_DAILY_USD=1.00", "DEMO_MONTHLY_USD=8.00", "DEMO_IP_DAILY_REQUESTS=15",
  # "DEMO_CODE_RUNS_PER_DAY=3", "DEMO_CODE_MAX_RUNS=10", "DEMO_CODE_PLANS_PER_DAY=10",
  # "RUN_BUDGET_USD=0.50", "PLAN_BUDGET_USD=0.15", "MAX_VARIABLES=10"
) -join ","

$Secrets = @(
  "GEMINI_API_KEY=gemini-api-key:latest",
  "PROXY_SECRET=demo-proxy-secret:latest",
  "SESSION_SECRET=demo-session-secret:latest",
  "TURNSTILE_SECRET=turnstile-secret:latest",
  "FRED_API_KEY=FRED_API_KEY:1",
  "USAGE_READ_TOKEN=demo-usage-token:latest"
) -join ","

# --no-cpu-throttling = instance-based billing: the pipeline is a background
#   asyncio task that keeps working after the HTTP response returns.
# --max-instances 1: run state lives in one process; a second instance would
#   break polling, quotas and per-code run scoping.
# --min-instances 0: scales to zero when nobody uses it (free tier).
gcloud run deploy $Service `
  --project $Project `
  --region $Region `
  --source . `
  --service-account $ServiceAccount `
  --allow-unauthenticated `
  --port 8000 `
  --cpu 1 `
  --memory 1Gi `
  --no-cpu-throttling `
  --min-instances 0 `
  --max-instances 1 `
  --concurrency 40 `
  --timeout 300 `
  --execution-environment gen2 `
  --add-volume "name=data,type=cloud-storage,bucket=$Bucket,mount-options=uid=10001;gid=10001" `
  --add-volume-mount "volume=data,mount-path=/data" `
  --set-env-vars $EnvVars `
  --set-secrets $Secrets
