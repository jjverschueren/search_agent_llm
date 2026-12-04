# Demo pública en Cloud Run (demo.jjverschueren.com)

Guía para publicar Index Search como demo con código de acceso, gratis en
Google Cloud Run, pagando solo el uso de Gemini (cubierto por el crédito
mensual de Google Cloud de Google AI Pro). Todos los comandos son de PowerShell
y se ejecutan desde la raíz del repositorio.

```
navegador ──► demo.jjverschueren.com (Cloudflare Worker, plan gratis)
                │  agrega X-Demo-Proxy-Secret, X-Demo-Host y la IP del visitante
                ▼
          Cloud Run us-central1 (1 instancia como máximo, escala a 0)
                │  PUBLIC_MODE=true: rechaza todo lo que no venga del Worker
                ├── /data = bucket de Cloud Storage (runs, códigos, contadores)
                └── GEMINI_API_KEY y demás secretos desde Secret Manager
```

Qué hace el modo público (`PUBLIC_MODE=true`; en local sigue apagado y nada cambia):

- Solo acepta pedidos con el secreto del Worker y el host `PUBLIC_HOST`. La URL
  `*.run.app` directa responde 403. `/docs` y `/openapi.json` no existen.
- Cada visitante entra con un código de acceso (uno por empresa o postulación)
  y pasa Cloudflare Turnstile. El código se cambia por una cookie firmada
  (HttpOnly, Secure, SameSite=Strict) válida 7 días.
- Cada código solo ve sus propias ejecuciones. El ejemplo grabado lo ven todos.
- Límites guardados en el bucket: por código, por red (IP) y un tope global
  en dólares por día y por mes. Cuando se alcanza uno, la página lo dice y
  enlaza al ejemplo grabado en jjverschueren.com.

## Límites por defecto

| Límite | Valor | Variable de entorno |
| --- | --- | --- |
| Tope de gasto diario (todas las empresas) | US$ 1,00 | `DEMO_DAILY_USD` |
| Tope de gasto mensual | US$ 8,00 | `DEMO_MONTHLY_USD` |
| Presupuesto máximo por ejecución | US$ 0,50 | `RUN_BUDGET_USD` |
| Presupuesto máximo por plan | US$ 0,15 | `PLAN_BUDGET_USD` |
| Variables por plan | 10 | `MAX_VARIABLES` |
| Ejecuciones por código y día | 3 | `DEMO_CODE_RUNS_PER_DAY` |
| Ejecuciones totales por código | 10 | `DEMO_CODE_MAX_RUNS` |
| Planes por código y día | 10 | `DEMO_CODE_PLANS_PER_DAY` |
| Planes + ejecuciones por red y día | 15 | `DEMO_IP_DAILY_REQUESTS` |
| Intentos fallidos de código por red y día | 10 | `DEMO_IP_DAILY_ACCESS_FAILURES` |

Cómo funciona el tope en dólares: antes de cada plan o ejecución se reserva su
presupuesto completo; si eso pasa el tope diario o mensual, se rechaza. Al
terminar, la reserva se reemplaza por el costo real (una ejecución como la
del ejemplo cuesta unos US$ 0,11). El costo se calcula con
`INPUT_USD_PER_MILLION` y `OUTPUT_USD_PER_MILLION` (por defecto 2 y 10 US$ por
millón de tokens): déjalos **iguales o por encima** del precio real del modelo
que uses, o el tope interno subestimará el gasto.

Los límites por código se pueden cambiar código por código en
`access_codes.json` (ver más abajo). Los demás se cambian en `deploy.ps1`.

## 0. Requisitos

- Google Cloud CLI: `winget install Google.CloudSDK`, luego abre una terminal nueva.
- Tu cuenta de Google con Google AI Pro, y una tarjeta para la cuenta de facturación.
- El dominio `jjverschueren.com` ya en Cloudflare.
- Python (el del proyecto sirve) para generar secretos y códigos.

```powershell
gcloud auth login
```

## 1. Proyecto y facturación con el crédito de Google AI Pro

1. Elige un id de proyecto único (minúsculas, números y guiones) y créalo:

   ```powershell
   $Project = "index-search-demo-xxxx"
   gcloud projects create $Project --name "Index Search demo"
   gcloud config set project $Project
   ```

2. Activa el crédito mensual de Google Cloud que trae Google AI Pro: entra con
   la misma cuenta al panel del Google Developer Program
   (https://developers.google.com/program, sección de beneficios) y activa el
   crédito de Google Cloud. Te pedirá una cuenta de facturación: crea una o
   elige la que vas a usar en este proyecto.
3. Vincula el proyecto a esa cuenta de facturación:

   ```powershell
   gcloud billing accounts list
   $Billing = "XXXXXX-XXXXXX-XXXXXX"   # el ACCOUNT_ID de la cuenta con el crédito
   gcloud billing projects link $Project --billing-account $Billing
   ```

4. Comprueba en la consola, **Facturación → Créditos**, que aparece el crédito.

## 2. Alerta de presupuesto (US$ 1 / 5 / 10)

La alerta mide el costo **antes** de descontar créditos, para avisarte aunque
el crédito lo cubra. Las alertas solo avisan por correo; lo que corta el gasto
es el tope interno de la app.

```powershell
gcloud services enable billingbudgets.googleapis.com
gcloud billing budgets create --billing-account $Billing `
  --display-name "Index Search demo" `
  --budget-amount 10USD `
  --filter-projects "projects/$Project" `
  --credit-types-treatment exclude-all-credits `
  --threshold-rule percent=0.10 `
  --threshold-rule percent=0.50 `
  --threshold-rule percent=1.00
```

## 3. APIs, cuenta de servicio y bucket

```powershell
gcloud services enable run.googleapis.com cloudbuild.googleapis.com `
  artifactregistry.googleapis.com secretmanager.googleapis.com storage.googleapis.com `
  generativelanguage.googleapis.com

$Region = "us-central1"
$Service = "index-search-demo"
$Bucket = "$Project-data"
$SA = "$Service@$Project.iam.gserviceaccount.com"

# Identidad con la que corre la app: solo lee sus secretos y usa su bucket.
gcloud iam service-accounts create $Service --display-name "Index Search demo"

# El build de `--source` usa la cuenta de servicio por defecto de Compute.
$Number = gcloud projects describe $Project --format "value(projectNumber)"
gcloud projects add-iam-policy-binding $Project `
  --member "serviceAccount:$Number-compute@developer.gserviceaccount.com" `
  --role roles/run.builder

# Bucket privado para DATA_DIR (runs, códigos y contadores).
gcloud storage buckets create "gs://$Bucket" --location $Region `
  --uniform-bucket-level-access --public-access-prevention
gcloud storage buckets add-iam-policy-binding "gs://$Bucket" `
  --member "serviceAccount:$SA" --role roles/storage.objectUser
```

## 4. Turnstile (anti-bots, gratis)

En Cloudflare: **Turnstile → Add widget**. Nombre `index-search-demo`, hostname
`demo.jjverschueren.com`, modo **Managed**. Copia la **Site key** (pública,
va en `deploy.ps1`) y la **Secret key** (va a Secret Manager en el paso 5).

## 5. Secretos

Cuatro secretos (Secret Manager regala 6 versiones activas al mes). Los
archivos temporales se borran al final; no los guardes en el repositorio.

```powershell
# Clave de Gemini: créala en https://aistudio.google.com/apikey eligiendo
# ESTE proyecto, para que su uso se cobre a la cuenta con el crédito.
python -c "import getpass; open('k.tmp','w').write(getpass.getpass('Gemini API key: ').strip())"
gcloud secrets create gemini-api-key --data-file k.tmp

python -c "import getpass; open('k.tmp','w').write(getpass.getpass('Turnstile secret key: ').strip())"
gcloud secrets create turnstile-secret --data-file k.tmp

python -c "import secrets; open('k.tmp','w').write(secrets.token_hex(32))"
gcloud secrets create demo-session-secret --data-file k.tmp

# Este también va al Worker (paso 8): guárdalo en tu gestor de contraseñas.
python -c "import secrets; open('proxy.tmp','w').write(secrets.token_hex(32))"
gcloud secrets create demo-proxy-secret --data-file proxy.tmp
Get-Content proxy.tmp

Remove-Item k.tmp

foreach ($Name in "gemini-api-key", "turnstile-secret", "demo-session-secret", "demo-proxy-secret") {
  gcloud secrets add-iam-policy-binding $Name `
    --member "serviceAccount:$SA" --role roles/secretmanager.secretAccessor
}
```

## 6. Códigos de acceso

Un código por empresa o postulación, en `access_codes.json` en la raíz del
bucket. Formato (ver `access_codes.example.json`):

```json
{
  "acme-3f9a2c71": {"label": "Acme", "expires": "2027-01-31"},
  "globex-b81d04e6": {"label": "Globex", "expires": "2027-01-15", "runs_per_day": 2, "max_runs": 5}
}
```

- El código: 8 a 64 letras, números, `-` o `_` (no distingue mayúsculas).
- `expires`: último día válido (UTC). Obligatorio.
- `runs_per_day`, `max_runs`, `plans_per_day`: opcionales; si faltan se usan los valores por defecto.
- `"disabled": true` revoca el código.

Generar un código y subir el archivo (guárdalo fuera del repositorio, por
ejemplo en `Documents\index-search\access_codes.json`):

```powershell
python -c "import secrets; print('acme-' + secrets.token_hex(4))"
gcloud storage cp "$HOME\Documents\index-search\access_codes.json" "gs://$Bucket/access_codes.json"
```

La app relee el archivo cuando cambia, sin redeploy (tarda alrededor de un
minuto por la caché del montaje). Si el JSON es inválido, la app rechaza
**todos** los códigos hasta que lo corrijas; revisa los logs (paso 10).

## 7. Desplegar

Edita las variables al inicio de `deploy\cloudrun\deploy.ps1` (proyecto, site
key de Turnstile, modelos iguales a tu `.env`) y ejecútalo:

```powershell
powershell -ExecutionPolicy Bypass -File deploy\cloudrun\deploy.ps1
```

La primera vez pregunta si crear el repositorio de Artifact Registry: responde
que sí. Al terminar imprime la URL `https://index-search-demo-....run.app`.
Comprueba que el acceso directo está cerrado (debe responder 403):

```powershell
curl.exe -i https://index-search-demo-XXXX.us-central1.run.app/
```

Para redesplegar después de cambiar código, vuelve a ejecutar `deploy.ps1`.

## 8. Worker y DNS en Cloudflare

1. **Workers & Pages → Create → Worker**, nombre `index-search-demo`, y
   reemplaza el código por el de `deploy/cloudrun/worker.js`. **Deploy**.
2. **Settings → Variables and Secrets**:
   - `ORIGIN_URL` (Text): la URL `*.run.app` del paso 7.
   - `PROXY_SECRET` (Secret): el valor de `proxy.tmp` del paso 5.
3. **Settings → Domains & Routes → Add → Custom domain**: `demo.jjverschueren.com`.
   Cloudflare crea el registro DNS y el certificado solo (no debe existir otro
   registro `demo`). Desactiva la ruta `workers.dev` en la misma pantalla.
4. Borra `proxy.tmp`: `Remove-Item proxy.tmp`.

Alternativa por consola: `deploy/cloudrun/wrangler.toml` (`npx wrangler secret put PROXY_SECRET` y `npx wrangler deploy`).

## 9. Probar

1. Abre https://demo.jjverschueren.com: debe aparecer la página de código.
2. Abre la demo sin código y escribe una consulta. Al pulsar Enter o **Draft plan**,
   comprueba que aparece el aviso del CV. Ingresa un código válido y verifica que
   la consulta original genera un plan; ejecuta el plan y descarga el Excel.
3. En una ventana privada, entra con otro código: en "Previous runs" solo
   debe verse el ejemplo, no la ejecución anterior.

## 9b. Despliegue automático desde GitHub

Cada `git push` a `main` corre el CI (ruff, mypy, pytest, revisión de secretos, en
Python 3.11 y 3.12) y, **solo si todo pasa**, el job `deploy` de
`.github/workflows/ci.yml` ejecuta el mismo `deploy.ps1` en GitHub Actions. Los
pull requests y las otras ramas solo corren el CI.

No hay claves guardadas en GitHub. El job entra a Google con Workload Identity
Federation:

- Pool `github`, proveedor `search-agent-llm`: solo acepta tokens de
  `jjverschueren/search_agent_llm` en `refs/heads/main`.
- Cuenta `github-deployer@index-search-demo-jjv.iam.gserviceaccount.com`, con
  `run.admin`, `cloudbuild.builds.editor`, `artifactregistry.reader`,
  `serviceusage.serviceUsageConsumer`, `logging.viewer`, `storage.admin` solo en el
  bucket `run-sources-...`, un rol propio `sourceBucketLister` (solo
  `storage.buckets.list/get`: `gcloud run deploy --source` lista los buckets del
  proyecto para encontrar el suyo) y permiso para actuar como la cuenta de la app y la
  de build.

Comandos con que se creó (una vez):

```powershell
$P = "index-search-demo-jjv"; $N = "152592922697"; $Repo = "jjverschueren/search_agent_llm"
$D = "github-deployer@$P.iam.gserviceaccount.com"
gcloud services enable iamcredentials.googleapis.com sts.googleapis.com
gcloud iam service-accounts create github-deployer --display-name "GitHub Actions deployer"
gcloud iam workload-identity-pools create github --location global --display-name "GitHub Actions"
gcloud iam workload-identity-pools providers create-oidc search-agent-llm --location global `
  --workload-identity-pool github --issuer-uri "https://token.actions.githubusercontent.com" `
  --attribute-mapping "google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref" `
  --attribute-condition "assertion.repository=='$Repo' && assertion.ref=='refs/heads/main'"
gcloud iam service-accounts add-iam-policy-binding $D --role roles/iam.workloadIdentityUser `
  --member "principalSet://iam.googleapis.com/projects/$N/locations/global/workloadIdentityPools/github/attribute.repository/$Repo"
foreach ($r in "roles/run.admin","roles/cloudbuild.builds.editor","roles/artifactregistry.reader","roles/serviceusage.serviceUsageConsumer","roles/logging.viewer") {
  gcloud projects add-iam-policy-binding $P --member "serviceAccount:$D" --role $r --condition None }
gcloud storage buckets add-iam-policy-binding "gs://run-sources-$P-us-central1" --member "serviceAccount:$D" --role roles/storage.admin
gcloud iam roles create sourceBucketLister --project $P --title "Source bucket lister" `
  --permissions "storage.buckets.list,storage.buckets.get" --stage GA
gcloud projects add-iam-policy-binding $P --member "serviceAccount:$D" `
  --role "projects/$P/roles/sourceBucketLister" --condition None
foreach ($sa in "index-search-demo@$P.iam.gserviceaccount.com","$N-compute@developer.gserviceaccount.com") {
  gcloud iam service-accounts add-iam-policy-binding $sa --member "serviceAccount:$D" --role roles/iam.serviceAccountUser }
```

Si renombras el repositorio, actualiza la condición del proveedor y el `principalSet`
(si no, el job falla al autenticarse). Para cortar el despliegue automático sin tocar
el código: `gcloud iam workload-identity-pools providers disable search-agent-llm --location global --workload-identity-pool github`.

## 10. Operación

```powershell
# Uso de hoy y del mes (dólares, contadores por código y red con hash)
gcloud storage cat "gs://$Bucket/public_limits.json"

# Logs
gcloud run services logs read $Service --region $Region --limit 50

# Revocar: pon "disabled": true (o borra la entrada) y vuelve a subir el archivo
gcloud storage cp "$HOME\Documents\index-search\access_codes.json" "gs://$Bucket/access_codes.json"

# Apagar la demo sin borrar nada (Cloud Run responderá 403 a todo)
gcloud run services remove-iam-policy-binding $Service --region $Region `
  --member allUsers --role roles/run.invoker
# Volver a encenderla
gcloud run services add-iam-policy-binding $Service --region $Region `
  --member allUsers --role roles/run.invoker

# Borrar ejecuciones viejas de visitantes
gcloud storage rm --recursive "gs://$Bucket/runs/2026*"
```

Cambiar un límite global: descomenta la línea en `deploy.ps1`, ajústala y vuelve a desplegar.

## Costos esperados

| Servicio | Gratis | Uso de la demo |
| --- | --- | --- |
| Cloud Run (instance-based, us-central1) | 240.000 vCPU-s y 450.000 GiB-s al mes | Cada visita mantiene la instancia hasta ~15 min: cientos de visitas al mes |
| Cloud Build | 2.500 min de build al mes | ~3 min por despliegue |
| Artifact Registry | 0,5 GB | Una imagen ~200 MB; borra las antiguas si acumulas despliegues |
| Cloud Storage | 5 GB en us-central1 | Pocos MB |
| Secret Manager | 6 versiones activas | 4 |
| Cloudflare Workers / Turnstile | 100.000 pedidos/día / gratis | Muy por debajo |
| Gemini | Pago por uso | Máximo US$ 8/mes por el tope interno, cubierto por el crédito de US$ 10 |

## Problemas comunes

- **403 en demo.jjverschueren.com**: el `PROXY_SECRET` del Worker no es igual al de
  Secret Manager, o `PUBLIC_HOST` no coincide con el dominio.
- **La app no arranca** (`PUBLIC_MODE needs ...` en los logs): falta un secreto o variable.
- **"Unknown or expired access code"**: revisa `expires` y el JSON del bucket.
- **"The anti-bot check failed"**: el hostname del widget de Turnstile debe ser `demo.jjverschueren.com`.
- **Errores de permisos al escribir en `/data`**: el montaje debe llevar
  `mount-options=uid=10001;gid=10001` (el usuario del contenedor).
- El `HEALTHCHECK` del Dockerfile no aplica en Cloud Run; en modo público
  `/healthz` exige el secreto del Worker. Ojo: Cloud Run reserva las rutas que terminan en `z`, así que `/healthz` en la URL `run.app` responde 404 de Google y nunca llega a la app.
