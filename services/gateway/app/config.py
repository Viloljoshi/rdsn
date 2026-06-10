from shared.settings import BaseAppSettings


class GatewaySettings(BaseAppSettings):
    """Gateway-specific settings.

    database_url: plain postgresql:// DSN — NOT postgresql+asyncpg://.
        The +asyncpg prefix is a SQLAlchemy dialect specifier; asyncpg.connect()
        does not accept it. SQLAlchemy is not in the gateway's Phase 1 deps.
        Revisit if an ORM is introduced in Phase 2.
    """

    service_name: str = "gateway"
    database_url: str = "postgresql://ledger_user:ledger_password_changeme@db-ledger/alias_ledger"
    redis_url: str = "redis://valkey:6379/0"

    # JWT verification — must match the value in the auth service.
    # No default — gateway refuses to start if JWT_SECRET is not set.
    jwt_secret: str

    # ── Edge enrollment / auth ───────────────────────────────────────────────
    # Edge JWTs are signed with a SEPARATE key (aud="edge") so a leaked edge
    # token — which lives on a lower-trust client host — is not a valid central
    # admin credential. Enrollment is disabled unless both are set.
    edge_jwt_secret: str = ""        # distinct from jwt_secret; empty disables edge auth
    edge_enroll_secret: str = ""     # per-org, short-TTL/rotatable; empty disables enrollment
    edge_token_expire_hours: int = 720  # bounded lifetime; edge re-enrolls to refresh

    # CORS — dashboard origin (comma-separated for multiple origins).
    frontend_origin: str = "http://localhost:3001"

    # Internal URL of the auth service (not on the frontend network).
    auth_service_url: str = "http://auth:8001"

    # MinIO — object storage for DICOM files (originals, anonymised, processed).
    # Defaults match MinIO's built-in dev credentials; production overrides via env.
    minio_endpoint: str = "minio:9000"
    minio_access_key: str = "minioadmin"
    minio_secret_key: str = "minioadmin"
    minio_secure: bool = False

    # Internal URL of the audit log service.
    audit_log_url: str = "http://audit-log:8005"

    # PACS Simulator webhook URL — seeds platform_settings on first start.
    # Leave empty to disable webhook delivery (non-demo environments).
    pacs_webhook_url: str = ""

    # Auto-send configuration — seeds platform_settings on first start.
    # mode: "off" | "same_pacs" | "custom_pacs"
    # destination_port stored as string in platform_settings; convert to int when needed.
    # protocol: "cstore" | "dicomweb" (STOW-RS). custom_pacs only; same_pacs is cstore.
    auto_send_mode: str = "off"
    auto_send_protocol: str = "cstore"
    auto_send_ae: str = ""
    auto_send_host: str = ""
    auto_send_port: str = "0"
    auto_send_url: str = ""

    # AES-256-GCM key for encrypting AI destination credentials at rest.
    # Must be a base64-encoded 32-byte secret.
    # Generate: python3 -c "import base64,os; print(base64.b64encode(os.urandom(32)).decode())"
    # Default: 32 zero bytes — for local development only; override in production.
    credentials_encryption_key: str = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="

    # Allow destinations whose host is a Docker-internal / single-label name
    # (e.g. "ai-vendor-simulator"). Safe for local demo deployments; must remain
    # False in production where SSRF protection is required.
    allow_internal_destinations: bool = False

    # Enable the platform-wide demo-reset endpoint (POST /admin/demo-reset).
    # When True, the endpoint wipes studies, alias_mappings, all Redis job queues,
    # and all MinIO bucket contents so the same study can be re-sent without
    # container restarts. Must remain False in production — the endpoint 404s
    # when this flag is not set.
    demo_mode: bool = False
