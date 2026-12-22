import hmac
import json
import os
from datetime import datetime, timezone

import dj_database_url
from django.conf import settings
from django.core.wsgi import get_wsgi_application
from django.db import connection
from django.http import JsonResponse
from django.urls import path
from django.views.decorators.csrf import csrf_exempt

# Configure minimal single-file Django settings for Vercel serverless
if not settings.configured:
    db_url = os.environ.get("DATABASE_URL", "").strip()
    if db_url:
        databases = {"default": dj_database_url.parse(db_url, conn_max_age=600, ssl_require=True)}
    else:
        # Local fallback (note: Vercel /tmp is ephemeral; use DATABASE_URL in production)
        sqlite_path = "/tmp/max_interconnect_erp.sqlite3" if os.environ.get("VERCEL") else "max_interconnect_erp.sqlite3"
        databases = {
            "default": {
                "ENGINE": "django.db.backends.sqlite3",
                "NAME": sqlite_path,
            }
        }

    settings.configure(
        DEBUG=os.environ.get("DJANGO_DEBUG", "False").lower() == "true",
        SECRET_KEY=os.environ.get("DJANGO_SECRET_KEY", "change-this-secret-in-vercel-env"),
        ALLOWED_HOSTS=["*"],
        ROOT_URLCONF=__name__,
        MIDDLEWARE=[
            "django.middleware.common.CommonMiddleware",
        ],
        DATABASES=databases,
        USE_TZ=True,
        TIME_ZONE="UTC",
    )


def ensure_snapshot_table():
    """Create the erp_snapshots table automatically on PostgreSQL or SQLite."""
    vendor = connection.vendor
    with connection.cursor() as cursor:
        if vendor == "postgresql":
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS erp_snapshots (
                    id BIGSERIAL PRIMARY KEY,
                    snapshot_json TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
        else:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS erp_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    snapshot_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )


def add_cors_headers(response):
    response["Access-Control-Allow-Origin"] = os.environ.get("CORS_ALLOW_ORIGIN", "*")
    response["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response["Access-Control-Allow-Headers"] = "Content-Type, X-ERP-Token, Accept"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def is_authorized(request):
    expected_token = os.environ.get("ERP_API_TOKEN", "").strip()
    if not expected_token:
        return True
    provided = request.headers.get("X-ERP-Token", "").strip()
    return bool(provided) and hmac.compare_digest(provided, expected_token)


@csrf_exempt
def snapshot_view(request):
    """GET returns the latest ERP snapshot; POST saves a new snapshot."""
    if request.method == "OPTIONS":
        return add_cors_headers(JsonResponse({}, status=204))

    if not is_authorized(request):
        return add_cors_headers(JsonResponse({"ok": False, "error": "Unauthorized"}, status=401))

    try:
        ensure_snapshot_table()
    except Exception as exc:
        return add_cors_headers(
            JsonResponse({"ok": False, "error": f"Database initialization failed: {exc}"}, status=500)
        )

    if request.method == "GET":
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT id, snapshot_json, created_at FROM erp_snapshots ORDER BY id DESC LIMIT 1"
                )
                row = cursor.fetchone()
            if not row:
                return add_cors_headers(JsonResponse({"ok": True, "snapshot": None}))
            decoded = json.loads(row[1])
            return add_cors_headers(
                JsonResponse(
                    {
                        "ok": True,
                        "id": int(row[0]),
                        "created_at": str(row[2]),
                        "snapshot": decoded,
                    }
                )
            )
        except Exception as exc:
            return add_cors_headers(
                JsonResponse({"ok": False, "error": f"Failed to read snapshot: {exc}"}, status=500)
            )

    if request.method == "POST":
        try:
            raw_body = request.body.decode("utf-8") if request.body else ""
            if not raw_body:
                return add_cors_headers(JsonResponse({"ok": False, "error": "Empty request body"}, status=400))
            payload = json.loads(raw_body)
            snapshot_data = payload.get("data") or payload.get("snapshot")
            if not isinstance(snapshot_data, dict):
                return add_cors_headers(
                    JsonResponse({"ok": False, "error": "Missing data or snapshot object"}, status=400)
                )

            encoded = json.dumps(snapshot_data, ensure_ascii=False)
            now_iso = datetime.now(timezone.utc).isoformat()
            vendor = connection.vendor

            with connection.cursor() as cursor:
                if vendor == "postgresql":
                    cursor.execute(
                        "INSERT INTO erp_snapshots (snapshot_json, created_at) VALUES (%s, %s) RETURNING id",
                        [encoded, now_iso],
                    )
                    new_id = cursor.fetchone()[0]
                else:
                    cursor.execute(
                        "INSERT INTO erp_snapshots (snapshot_json, created_at) VALUES (%s, %s)",
                        [encoded, now_iso],
                    )
                    new_id = cursor.lastrowid

            return add_cors_headers(
                JsonResponse({"ok": True, "id": int(new_id), "saved_at": now_iso})
            )
        except Exception as exc:
            return add_cors_headers(
                JsonResponse({"ok": False, "error": f"Failed to save snapshot: {exc}"}, status=500)
            )

    return add_cors_headers(JsonResponse({"ok": False, "error": "Method not allowed"}, status=405))


def health_view(_request):
    return add_cors_headers(
        JsonResponse(
            {
                "ok": True,
                "service": "MAX INTERCONNECT ERP Django API",
                "database": connection.vendor,
                "persistent": connection.vendor == "postgresql",
            }
        )
    )


urlpatterns = [
    path("api/health", health_view),
    path("api/snapshot", snapshot_view),
    path("api/snapshot/", snapshot_view),
    path("api/index.py", snapshot_view),
]

# Vercel Python runtime looks for `app`
app = get_wsgi_application()