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



async def store_candidate(client: httpx.AsyncClient, payload: dict[str, Any]) -> dict[str, Any]:
    """Persist one validated inactive candidate; never approve or activate it."""
    errors = validate_calibration_contract(payload)
    if errors:
        raise ValueError("Invalid calibration candidate: " + ", ".join(errors))
    if payload.get("status") != "candidate":
        raise ValueError("Only candidate status may be inserted by replay.")
    if not is_configured():
        raise RuntimeError("Supabase calibration registry is not configured.")
    row = {
        "calibration_id": payload["calibration_id"],
        "contract_version": payload["contract_version"],
        "version": payload["version"],
        "symbol": payload.get("asset") or "*",
        "horizon_min": int(payload.get("horizon_min") or 0),
        "regime": payload.get("regime") or "any",
        "parameters": payload["parameters"],
        "checksum": payload["checksum"],
        "validation": payload.get("validation") or {},
        "status": "candidate",
        "active": False,
        "approved_at": None,
    }
    headers = {**_headers(), "Content-Type": "application/json",
               "Prefer": "resolution=ignore-duplicates,return=representation"}
    response = await client.post(
        os.getenv("SUPABASE_URL", "").rstrip("/") + "/rest/v1/" + TABLE,
        json=row, headers=headers, timeout=20,
    )
    if response.status_code >= 400:
        raise RuntimeError(
            f"Calibration candidate insert HTTP {response.status_code}: {response.text[:250]}"
        )
    body = response.json() if response.content else []
    return body[0] if isinstance(body, list) and body else row



async def approve_candidate(client: httpx.AsyncClient, calibration_id: str) -> dict[str, Any]:
    """Atomically replace the active calibration after explicit admin approval."""
    if not is_configured():
        raise RuntimeError("Supabase calibration registry is not configured.")
    base = os.getenv("SUPABASE_URL", "").rstrip("/") + "/rest/v1/" + TABLE
    response = await client.get(
        base,
        params={
            "select": "*", "calibration_id": f"eq.{calibration_id}",
            "status": "eq.candidate", "active": "eq.false", "limit": "1",
        },
        headers=_headers(), timeout=15,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Candidate lookup HTTP {response.status_code}: {response.text[:250]}")
    rows = response.json()
    if not rows:
        raise ValueError("Inactive candidate not found; it may already be approved or rejected.")
    row = rows[0]
    payload = {
        "contract_version": row.get("contract_version"),
        "calibration_id": row.get("calibration_id"),
        "version": row.get("version"), "status": row.get("status"),
        "asset": row.get("symbol"), "horizon_min": row.get("horizon_min"),
        "regime": row.get("regime") or "any",
        "parameters": row.get("parameters") or {},
        "checksum": row.get("checksum"),
    }
    errors = validate_calibration_contract(payload)
    if errors:
        raise ValueError("Candidate contract invalid: " + ", ".join(errors))
    rpc = await client.post(
        os.getenv("SUPABASE_URL", "").rstrip("/") + "/rest/v1/rpc/approve_fp_live_calibration",
        json={"p_calibration_id": calibration_id},
        headers={**_headers(), "Content-Type": "application/json"},
        timeout=20,
    )
    if rpc.status_code >= 400:
        raise RuntimeError(f"Candidate approval RPC HTTP {rpc.status_code}: {rpc.text[:250]}")
    body = rpc.json() if rpc.content else []
    return body[0] if isinstance(body, list) and body else {"calibration_id": calibration_id, "approved": True}
