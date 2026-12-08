import pytest

from backend.adaptive_intelligence.contract import calibration_checksum
from backend.adaptive_intelligence.registry import load_active_calibration


class FakeResponse:
    status_code = 200
    def __init__(self, rows):
        self._rows = rows
        self.text = ""
    def json(self):
        return self._rows


class FakeClient:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
    async def get(self, url, params, headers, timeout):
        self.calls.append(params)
        return FakeResponse(self.rows if len(self.calls) == 1 else [])


@pytest.mark.asyncio
async def test_registry_loads_only_checksum_valid_approved_active_parameters(monkeypatch):
    from backend.adaptive_intelligence.contract import DEFAULT_PARAMETERS
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "sb_secret_test")
    row = {
        "contract_version": 1, "calibration_id": "registry-1", "version": "v7",
        "status": "approved", "symbol": "BTCUSDT", "horizon_min": 15,
        "regime": "TREND", "parameters": {**DEFAULT_PARAMETERS, "drift_scale": 1.1},
        "active": True,
    }
    payload = {
        "contract_version": row["contract_version"], "calibration_id": row["calibration_id"],
        "version": row["version"], "status": row["status"], "asset": row["symbol"],
        "horizon_min": row["horizon_min"], "regime": row["regime"],
        "parameters": row["parameters"],
    }
    row["checksum"] = calibration_checksum(payload)
    client = FakeClient([row])
    result = await load_active_calibration(client, symbol="BTCUSDT", horizon_min=15)
    assert result is not None
    assert result["parameters"]["drift_scale"] == 1.1
    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_registry_returns_none_when_not_configured(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    assert await load_active_calibration(object(), symbol="BTCUSDT", horizon_min=15) is None
