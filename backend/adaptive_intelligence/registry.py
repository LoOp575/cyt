"""Read-only loader for approved FP Live calibration parameters."""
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
    headers = {"apikey": key, "Accept": "application/json"}
    if not key.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {key}"
    return headers

async def load_active_calibration(client: httpx.AsyncClient, *, symbol: str,
                                  horizon_min: int) -> dict[str, Any] | None:
    """Load exact asset/horizon approval, then optional global fallback."""
    if not is_configured():
        return None
    base = os.getenv("SUPABASE_URL", "").rstrip("/") + "/rest/v1/" + TABLE
    for asset, horizon in ((symbol.upper(), int(horizon_min)), ("*", 0)):
        try:
            response = await client.get(base, params={
                "select": "*", "symbol": f"eq.{asset}", "horizon_min": f"eq.{horizon}",
                "active": "eq.true", "status": "eq.approved",
                "order": "approved_at.desc", "limit": "1",
            }, headers=_headers(), timeout=15)
        except httpx.HTTPError:
            # Registry outages must not take down FP Live; baseline remains safe.
            return None
        if response.status_code == 404 or response.status_code >= 500:
            return None
        if response.status_code >= 400:
            raise RuntimeError(f"Calibration registry HTTP {response.status_code}: {response.text[:250]}")
        rows = response.json()
        if not rows:
            continue
        row = rows[0]
        payload = {
            "contract_version": row.get("contract_version"),
            "calibration_id": row.get("calibration_id"), "version": row.get("version"),
            "status": row.get("status"), "asset": row.get("symbol"),
            "horizon_min": row.get("horizon_min"), "regime": row.get("regime") or "any",
            "parameters": row.get("parameters") or {}, "checksum": row.get("checksum"),
        }
        if not validate_calibration_contract(payload):
            return payload
    return None
