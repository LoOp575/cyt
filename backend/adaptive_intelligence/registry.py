"""Read-only loader for the approved FP Live calibration registry."""

from __future__ import annotations

import os
from typing import Any

import httpx

from .contract import validate_calibration_contract

TABLE = "fp_live_calibration_registry"


def is_configured() -> bool:
    return bool(os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_SERVICE_ROLE_KEY"))


def _headers() -> dict[str, str]:
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    result = {"apikey": key, "Accept": "application/json"}
    if not key.startswith("sb_secret_"):
        result["Authorization"] = f"Bearer {key}"
    return result


async def load_active_calibration(client: httpx.AsyncClient, *,
                                  symbol: str, horizon_min: int) -> dict[str, Any] | None:
    """Load exact asset/horizon approval, then optional global fallback."""
    if not is_configured():
        return None
    base = os.getenv("SUPABASE_URL", "").rstrip("/") + "/rest/v1/" + TABLE
    contexts = [(symbol.upper(), int(horizon_min)), ("*", 0)]
    for asset, horizon in contexts:
        response = await client.get(base, params={
            "select": "*", "symbol": f"eq.{asset}",
            "horizon_min": f"eq.{horizon}", "active": "eq.true",
            "status": "eq.approved", "order": "approved_at.desc",
            "limit": "1",
        }, headers=_headers(), timeout=15)
        if response.status_code >= 400:
            raise RuntimeError(f"Calibration registry HTTP {response.status_code}: {response.text[:250]}")
        rows = response.json()
        if not rows:
            continue
        row = rows[0]
        payload = {
            "contract_version": row.get("contract_version"),
            "calibration_id": row.get("calibration_id"),
            "version": row.get("version"),
            "status": row.get("status"),
            "asset": row.get("symbol"),
            "horizon_min": row.get("horizon_min"),
            "regime": row.get("regime") or "any",
            "parameters": row.get("parameters") or {},
            "checksum": row.get("checksum"),
        }
        if validate_calibration_contract(payload):
            # A corrupt registry entry is never passed to the numerical engine.
            continue
        return payload
    return None
