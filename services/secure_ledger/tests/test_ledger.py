"""Tests for the Secure Ledger internal API.

asyncpg is mocked — these tests verify encryption/decryption logic,
routing, and org-key isolation in isolation from the database.
The integration test (real DB + asyncpg pool) is deferred to Unit 12a.
"""

import base64
import json
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient

# ── Test keys ────────────────────────────────────────────────────────────────
# Fixed 32-byte key encoded as base64 — used for all tests.
TEST_KEY_BYTES = b"\xAA" * 32
TEST_KEY_B64 = base64.b64encode(TEST_KEY_BYTES).decode()

ORG_ID = "demo-org"
UNKNOWN_ORG = "unknown-org"


# ── asyncpg mock helpers ─────────────────────────────────────────────────────


class _FakeAcquireCtx:
    """Async context manager that yields a mock asyncpg connection."""

    def __init__(self, conn: AsyncMock) -> None:
        self._conn = conn

    async def __aenter__(self) -> AsyncMock:
        return self._conn

    async def __aexit__(self, *args) -> None:
        pass


@pytest.fixture
def mock_conn() -> AsyncMock:
    conn = AsyncMock()
    conn.execute = AsyncMock(return_value=None)
    conn.fetchrow = AsyncMock(return_value=None)
    return conn


@pytest.fixture
def mock_pool(mock_conn: AsyncMock) -> MagicMock:
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=_FakeAcquireCtx(mock_conn))
    pool.close = AsyncMock()
    return pool


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost/test")
    monkeypatch.setenv("LEDGER_ORG_KEY_DEMO_ORG", TEST_KEY_B64)
    # Lazy import — LedgerSettings() reads env vars at module init time
    from app.main import create_app
    return create_app()


@pytest.fixture
async def client(app, mock_pool):
    """AsyncClient with asyncpg pool injected directly onto app.state.

    httpx's ASGITransport does not trigger ASGI lifespan events, so we
    bypass the lifespan by setting db_pool on app.state ourselves.
    """
    app.state.db_pool = mock_pool
    # raise_app_exceptions=False: Starlette re-raises after sending the 500
    # response; without this flag httpx propagates the exception to the test
    # instead of returning the 500 Response object.
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as c:
        yield c


# ── Health endpoints ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_liveness(client):
    response = await client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "secure-ledger"}


@pytest.mark.asyncio
async def test_readiness_healthy(client, mock_conn):
    mock_conn.execute.return_value = None  # SELECT 1 succeeds
    response = await client.get("/health/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_readiness_db_down(client, mock_conn):
    """DB probe failure returns 503 — gates dependent service startup."""
    mock_conn.execute.side_effect = Exception("connection refused")
    response = await client.get("/health/ready")
    assert response.status_code == 503
    assert response.json()["status"] == "degraded"


# ── Happy path ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_store_returns_201(client, mock_conn):
    """POST /store returns 201 and the alias_id."""
    alias_id = uuid4()
    response = await client.post(
        "/internal/ledger/store",
        json={
            "alias_id": str(alias_id),
            "org_id": ORG_ID,
            "phi_payload": {"PatientName": "Doe^John", "PatientID": "MRN-001"},
        },
    )
    assert response.status_code == 201
    data = response.json()
    assert data["status"] == "stored"
    assert data["alias_id"] == str(alias_id)


@pytest.mark.asyncio
async def test_store_encrypts_and_inserts(client, mock_conn):
    """Store calls INSERT with encrypted bytes — not plaintext PHI."""
    alias_id = uuid4()
    phi = {"PatientName": "Doe^John"}

    await client.post(
        "/internal/ledger/store",
        json={"alias_id": str(alias_id), "org_id": ORG_ID, "phi_payload": phi},
    )

    mock_conn.execute.assert_awaited_once()
    _, insert_alias_id, insert_org_id, ciphertext, nonce = (
        mock_conn.execute.call_args[0]
    )
    assert UUID(str(insert_alias_id)) == alias_id
    assert insert_org_id == ORG_ID
    # Ciphertext must not contain plaintext PatientName
    assert b"Doe" not in ciphertext


@pytest.mark.asyncio
async def test_store_then_lookup_roundtrip(client, mock_conn):
    """POST /store then GET /lookup returns the original phi_payload."""
    alias_id = uuid4()
    original_phi = {"PatientName": "Doe^John", "PatientID": "MRN-001"}

    # Step 1: store
    await client.post(
        "/internal/ledger/store",
        json={
            "alias_id": str(alias_id),
            "org_id": ORG_ID,
            "phi_payload": original_phi,
        },
    )

    # Capture what was stored so we can set up the fetchrow mock
    _, _, _, stored_ciphertext, stored_nonce = mock_conn.execute.call_args[0]

    # Step 2: set up fetchrow to return what was stored
    mock_conn.fetchrow.return_value = {
        "encrypted_phi": stored_ciphertext,
        "nonce": stored_nonce,
    }

    # Step 3: lookup
    response = await client.get(f"/internal/ledger/{ORG_ID}/{alias_id}")

    assert response.status_code == 200
    assert response.json() == original_phi


@pytest.mark.asyncio
async def test_lookup_nonexistent_alias_returns_404(client, mock_conn):
    """GET /lookup for a non-existent alias_id returns 404."""
    mock_conn.fetchrow.return_value = None

    response = await client.get(f"/internal/ledger/{ORG_ID}/{uuid4()}")

    assert response.status_code == 404


# ── Error paths ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_store_unknown_org_returns_404(client, mock_conn):
    """POST /store with an unknown org_id returns 404 (no key configured)."""
    response = await client.post(
        "/internal/ledger/store",
        json={
            "alias_id": str(uuid4()),
            "org_id": UNKNOWN_ORG,
            "phi_payload": {"PatientName": "Doe^John"},
        },
    )
    assert response.status_code == 404
    mock_conn.execute.assert_not_awaited()  # key check must short-circuit before DB


@pytest.mark.asyncio
async def test_lookup_unknown_org_returns_404(client, mock_conn):
    """GET /lookup for an unknown org_id returns 404 — does not hit DB."""
    response = await client.get(f"/internal/ledger/{UNKNOWN_ORG}/{uuid4()}")

    assert response.status_code == 404
    mock_conn.fetchrow.assert_not_awaited()  # key check must short-circuit before DB


@pytest.mark.asyncio
async def test_lookup_wrong_org_returns_404(client, mock_conn):
    """GET /lookup for the correct alias_id under a different org returns 404.

    Prevents cross-org data leakage: the DB query filters on BOTH alias_id
    AND org_id, so a caller from org_B cannot read org_A's data.
    """
    # alias_id exists but org_id does NOT match — DB returns no row
    mock_conn.fetchrow.return_value = None

    alias_id = uuid4()
    # We have LEDGER_ORG_KEY_DEMO_ORG but not another_org, so use demo-org
    # with a mismatched alias_id (simulating a row owned by a different org)
    response = await client.get(f"/internal/ledger/{ORG_ID}/{alias_id}")

    assert response.status_code == 404
    # Verify the DB query included org_id as a filter parameter
    _, db_alias_id, db_org_id = mock_conn.fetchrow.call_args[0]
    assert db_org_id == ORG_ID


# ── Edge cases ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_non_ascii_phi_roundtrips_correctly(client, mock_conn):
    """PHI with non-ASCII characters (accents, kanji) survives JSON encode/decrypt."""
    alias_id = uuid4()
    phi = {
        "PatientName": "Müller^Jürgen",
        "PatientName_Kanji": "田中^太郎",
        "AccentedNote": "café",
    }

    await client.post(
        "/internal/ledger/store",
        json={"alias_id": str(alias_id), "org_id": ORG_ID, "phi_payload": phi},
    )

    _, _, _, stored_ciphertext, stored_nonce = mock_conn.execute.call_args[0]
    mock_conn.fetchrow.return_value = {
        "encrypted_phi": stored_ciphertext,
        "nonce": stored_nonce,
    }

    response = await client.get(f"/internal/ledger/{ORG_ID}/{alias_id}")

    assert response.status_code == 200
    assert response.json() == phi


@pytest.mark.asyncio
async def test_ciphertext_tamper_returns_500(client, mock_conn):
    """A bit-flip in the stored ciphertext triggers GCM InvalidTag — not silent garbage."""
    alias_id = uuid4()
    phi = {"PatientName": "Doe^Jane"}

    await client.post(
        "/internal/ledger/store",
        json={"alias_id": str(alias_id), "org_id": ORG_ID, "phi_payload": phi},
    )

    _, _, _, stored_ciphertext, stored_nonce = mock_conn.execute.call_args[0]
    # Flip the first byte of the ciphertext
    tampered = bytes([stored_ciphertext[0] ^ 0xFF]) + stored_ciphertext[1:]

    mock_conn.fetchrow.return_value = {
        "encrypted_phi": tampered,
        "nonce": stored_nonce,
    }

    response = await client.get(f"/internal/ledger/{ORG_ID}/{alias_id}")

    # InvalidTag from cryptography.hazmat — FastAPI converts unhandled exception to 500
    assert response.status_code == 500


# ── Config validation ─────────────────────────────────────────────────────────


def test_malformed_org_key_raises_at_startup(monkeypatch):
    """A non-base64 key value raises ValidationError before any request is served."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost/test")
    monkeypatch.setenv("LEDGER_ORG_KEY_DEMO_ORG", "not-valid-base64!!!")
    import pydantic
    from app.config import LedgerSettings
    with pytest.raises(pydantic.ValidationError, match="not valid base64"):
        LedgerSettings()


def test_wrong_length_org_key_raises_at_startup(monkeypatch):
    """A key that decodes to != 32 bytes raises ValidationError at startup."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost/test")
    # 16 bytes, not 32
    short_key = base64.b64encode(b"A" * 16).decode()
    monkeypatch.setenv("LEDGER_ORG_KEY_DEMO_ORG", short_key)
    import pydantic
    from app.config import LedgerSettings
    with pytest.raises(pydantic.ValidationError, match="32 bytes"):
        LedgerSettings()


@pytest.mark.asyncio
async def test_nonce_tamper_returns_500(client, mock_conn):
    """A bit-flip in the stored nonce also triggers GCM InvalidTag — column is verified."""
    alias_id = uuid4()
    phi = {"PatientName": "Doe^Jane"}

    await client.post(
        "/internal/ledger/store",
        json={"alias_id": str(alias_id), "org_id": ORG_ID, "phi_payload": phi},
    )

    _, _, _, stored_ciphertext, stored_nonce = mock_conn.execute.call_args[0]
    # Flip the first byte of the nonce (distinct from ciphertext tamper test)
    tampered_nonce = bytes([stored_nonce[0] ^ 0xFF]) + stored_nonce[1:]

    mock_conn.fetchrow.return_value = {
        "encrypted_phi": stored_ciphertext,
        "nonce": tampered_nonce,
    }

    response = await client.get(f"/internal/ledger/{ORG_ID}/{alias_id}")

    assert response.status_code == 500


@pytest.mark.asyncio
async def test_store_idempotent(client, mock_conn):
    """A second POST with the same alias_id returns 201 without error (ON CONFLICT DO NOTHING)."""
    alias_id = uuid4()
    phi = {"PatientName": "Doe^John"}

    for _ in range(2):
        response = await client.post(
            "/internal/ledger/store",
            json={"alias_id": str(alias_id), "org_id": ORG_ID, "phi_payload": phi},
        )
        assert response.status_code == 201
        assert response.json()["alias_id"] == str(alias_id)

    # Both calls hit the DB — application code does not de-duplicate
    assert mock_conn.execute.await_count == 2
