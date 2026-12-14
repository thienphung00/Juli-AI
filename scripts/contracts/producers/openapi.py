"""``contracts/openapi.json``: the FastAPI app's OpenAPI document."""

from __future__ import annotations

import os

OUTPUT = "openapi.json"


def build() -> dict:
    # The ASGI entrypoint reads these at import; the values are placeholders and never used
    # to connect (importing builds the app, it does not start the lifespan).
    os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    os.environ.setdefault("SUPABASE_JWT_SECRET", "contracts-generator-placeholder")
    from juli_backend.api.main import app

    return app.openapi()
