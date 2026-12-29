# GCP Lean Deploy Runbook (استغلال رصيد Google Cloud \$10/شهرياً)

هذا الدليل يوضح كيفية تشغيل منصة **AI-First Application Platform** على **Google Cloud Platform** بأقل تكلفة ممكنة (ضمن رصيد \$10/شهرياً لحساب Google AI Pro) مع الحفاظ على عزل **3-Role PostgreSQL `FORCE RLS`** والأمان الإنتاجي الكامل (`validate_runtime_security` Fail-Fast).

---

## 1. الخيار الموصى به للميزانية المحدودة (<= \$10/شهرياً)

| المكوّن | الخدمة المقترحة على GCP | التكلفة التقديرية |
| :--- | :--- | :--- |
| **تطبيق FastAPI + HTMX + AI Engine** | **Google Cloud Run** (`min-instances=0`, `1 vCPU`, `1 GiB RAM`, مجاني حتى 2M طلب/شهر) **أو** VM **`e2-micro`** في `us-central1` (ضمن الـ Free Tier) | \$0 – \$4 / شهر |
| **قاعدة البيانات PostgreSQL 16 + `pgvector`** | Docker `pgvector/pgvector:pg16` على نفس الـ `e2-small` **أو** **Neon / Supabase PostgreSQL Free Tier** (يوفّر SSL + `pgvector` مجاناً) | \$0 – \$6 / شهر |
| **الأسرار (`JWT_SECRET`, `FERNET_MASTER_KEY`)** | **Google Secret Manager** (أول 6 أسرار مجانية شهرياً) | \$0 / شهر |
| **بناء وتخزين الصورة** | **Artifact Registry** (أول 500MB مجانية) | \$0 / شهر |

---

## 2. متغيرات البيئة الإلزامية في الإنتاج (`APP_ENV=production`)

المنصة ترفض الإقلاع تلقائياً (Fail-Fast) إذا كان أي من المتغيرات التالية مفقوداً أو ضعيفاً:

- `APP_ENV=production`
- `AUTH_ENFORCE_JWT=true`
- `JWT_SECRET` (مفتاح عشوائي >= 32 بايت: `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`)
- `FERNET_MASTER_KEY` (مفتاح Fernet صالح أو عدة مفاتيح مفصولة بفاصلة للتدوير: `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`)
- `DATABASE_URL` (اتصال الدور `app_user` بصلاحية `NOSUPERUSER NOBYPASSRLS`)
- `DATABASE_OWNER_URL` (اتصال الدور `app_owner` لتشغيل `aifw db-upgrade`)
- `DATABASE_ADMIN_URL` (اتصال الدور `app_admin` المعزول لـ `/admin` فقط)
- `GEMINI_API_KEY` (أو مفتاح أي مزوّد يدعمه `LiteLLM`)

---

## 3. خطوات البناء والنشر على Cloud Run

```bash
# 1. مصادقة gcloud واختيار المشروع
gcloud auth login
gcloud config set project YOUR_GCP_PROJECT_ID

# 2. تفعيل الخدمات المطلوبة
gcloud services enable run.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com

# 3. إنشاء مستودع Artifact Registry وبناء الصورة
gcloud artifacts repositories create aifw-repo --repository-format=docker --location=europe-west1
docker build -f infra/docker/Dockerfile -t europe-west1-docker.pkg.dev/YOUR_GCP_PROJECT_ID/aifw-repo/platform:v1.0.0 .
docker push europe-west1-docker.pkg.dev/YOUR_GCP_PROJECT_ID/aifw-repo/platform:v1.0.0

# 4. النشر على Cloud Run مع ربط الأسرار من Secret Manager
gcloud run deploy ai-first-platform \
  --image europe-west1-docker.pkg.dev/YOUR_GCP_PROJECT_ID/aifw-repo/platform:v1.0.0 \
  --region europe-west1 \
  --allow-unauthenticated \
  --memory 1Gi \
  --min-instances 0 \
  --max-instances 2 \
  --set-env-vars "APP_ENV=production,AUTH_ENFORCE_JWT=true,DEFAULT_LOCALE=ar" \
  --set-secrets "JWT_SECRET=aifw-jwt-secret:latest,FERNET_MASTER_KEY=aifw-fernet-key:latest,DATABASE_URL=aifw-db-app:latest,DATABASE_OWNER_URL=aifw-db-owner:latest,DATABASE_ADMIN_URL=aifw-db-admin:latest,GEMINI_API_KEY=aifw-gemini-key:latest"
```

---

## 4. فحص ما بعد النشر (Post-Deploy Smoke Check)

```bash
# 1. التحقق من الصحة وpgvector والوحدات المحملة
curl -fsS https://YOUR-SERVICE-URL/health

# 2. إنشاء أول منظمة وحساب مدير عبر Bootstrap (مرة واحدة)
curl -fsS -X POST https://YOUR-SERVICE-URL/api/v1/auth/bootstrap \
  -H "Content-Type: application/json" \
  -d '{"org_slug":"main-org","org_name":"Main Org","admin_email":"admin@example.com","admin_name":"Admin","admin_password":"StrongPassword#2026"}'
```
