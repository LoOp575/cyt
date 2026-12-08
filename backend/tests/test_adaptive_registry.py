import asyncio
from backend.adaptive_intelligence.contract import calibration_checksum, DEFAULT_PARAMETERS
from backend.adaptive_intelligence.registry import load_active_calibration

class FakeResponse:
    status_code = 200
    text = ""
    def __init__(self, rows): self._rows = rows
    def json(self): return self._rows

class FakeClient:
    def __init__(self, rows): self.rows, self.calls = rows, []
    async def get(self, url, params, headers, timeout):
        self.calls.append(params)
        return FakeResponse(self.rows if len(self.calls) == 1 else [])

def test_registry_loads_approved_checksum_valid_parameters(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "sb_secret_test")
    row = {
        "contract_version": 1, "calibration_id": "registry-1", "version": "v7",
        "status": "approved", "symbol": "BTCUSDT", "horizon_min": 15,
        "regime": "TREND", "parameters": {**DEFAULT_PARAMETERS, "drift_scale": 1.1},
        "active": True,
    }
    body = {"contract_version": 1, "calibration_id": "registry-1", "version": "v7",
            "status": "approved", "asset": "BTCUSDT", "horizon_min": 15,
            "regime": "TREND", "parameters": row["parameters"]}
    row["checksum"] = calibration_checksum(body)
    client = FakeClient([row])
    result = asyncio.run(load_active_calibration(client, symbol="BTCUSDT", horizon_min=15))
    assert result["parameters"]["drift_scale"] == 1.1
    assert len(client.calls) == 1

def test_registry_is_disabled_without_supabase_credentials(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    assert asyncio.run(load_active_calibration(object(), symbol="BTCUSDT", horizon_min=15)) is None
