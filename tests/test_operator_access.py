import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from shadowgw.access import OperatorAccess


def test_operator_boundary(monkeypatch):
    monkeypatch.setenv("SHADOWGW_ENV", "production")
    monkeypatch.delenv("SHADOWGW_OPERATOR_PASSWORD", raising=False)
    with pytest.raises(ValueError):
        OperatorAccess(Starlette())
    monkeypatch.setenv("SHADOWGW_OPERATOR_PASSWORD", "x" * 40)
    with TestClient(OperatorAccess(Starlette())) as client:
        assert client.get("/").status_code == 401
        auth = ("operator", "x" * 40)
        assert client.get("/", auth=auth).status_code == 404
        assert client.post("/", auth=auth, headers={"Origin": "https://other.example"}).status_code == 403
