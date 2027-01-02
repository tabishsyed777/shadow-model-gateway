from __future__ import annotations


from shadowgw.providers import FakeProvider


def _body(index: int = 1, task_type: str = "qa") -> dict:
    return {
        "messages": [{"role": "user", "content": f"hello {index}"}],
        "task_type": task_type,
    }


def _expected(settings, body: dict) -> dict:
    payload = {k: v for k, v in body.items() if k not in {"task_type", "run_id", "metadata"}}
    return FakeProvider({}).complete(
        payload, settings.production_model, 1.0, body["task_type"]
    ).raw


def test_production_response_is_unchanged(harness_factory) -> None:
    harness = harness_factory()
    with harness.client() as client:
        response = client.post("/v1/chat/completions", json=_body())
    assert response.status_code == 200
    assert response.json() == _expected(harness.settings, _body())


def test_invalid_request(harness_factory) -> None:
    harness = harness_factory()
    with harness.client() as client:
        response = client.post("/v1/chat/completions", json={"messages": "nope"})
    assert response.status_code == 400


def test_production_failure_returns_502_and_no_shadow(harness_factory) -> None:
    harness = harness_factory(production=FakeProvider({"down": True}))
    with harness.client() as client:
        response = client.post("/v1/chat/completions", json=_body())
        harness.shadow.wait_idle()
    assert response.status_code == 502
    assert harness.storage.list_calls(role="candidate") == []


def test_report_and_dashboard(harness_factory) -> None:
    harness = harness_factory()
    with harness.client() as client:
        client.post("/v1/chat/completions", json=_body(1, "qa"))
        client.post("/v1/chat/completions", json=_body(2, "tool_use"))
        harness.shadow.wait_idle()
        pair = next(
            pair for pair in harness.storage.list_pairs() if pair["task_type"] == "qa"
        )
        review = client.post(
            f"/api/review/{pair['id']}",
            json={
                "reviewer": "alice",
                "a_acceptable": True,
                "b_acceptable": False,
                "same_or_different": "materially_different",
                "reason": "A answered the question.",
            },
        )
        assert review.status_code == 200

        report = client.get("/api/report?format=json&run_id=live").json()
        assert report["decision"]["decision"] == "INSUFFICIENT EVIDENCE"
        assert report["manifest"]["reviewed_pairs"] == 1
        assert report["manifest"]["thresholds_sha256"]
        assert report["manifest"]["caveat"]

        markdown = client.get("/api/report?format=md&run_id=live")
        assert markdown.status_code == 200
        assert "INSUFFICIENT EVIDENCE" in markdown.text

        dashboard = client.get("/api/dashboard?task_type=qa").json()["metrics"]
        assert dashboard["pairs"]["reviewed"] == 1
        other = client.get("/api/dashboard?task_type=extraction").json()["metrics"]
        assert other["pairs"]["reviewed"] == 0


def test_dashboard_ui_is_served(harness_factory) -> None:
    harness = harness_factory()
    with harness.client() as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "Blind review" in page.text
        assert "A and B in random order" in page.text
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/static/styles.css").status_code == 200


def test_kill_switch_api(harness_factory) -> None:
    harness = harness_factory()
    with harness.client() as client:
        assert client.get("/healthz").json()["shadow_enabled"] is True
        assert client.post("/api/admin/kill-switch", json={"enabled": False}).json() == {
            "shadow_enabled": False
        }
        assert client.get("/healthz").json()["shadow_enabled"] is False
        assert client.post("/api/admin/kill-switch", json={"enabled": True}).json() == {
            "shadow_enabled": True
        }


def test_invalid_switch_does_not_change_state(harness_factory):
    with harness_factory().client() as client:
        for value in ("false", 1, None):
            assert client.post("/api/admin/kill-switch", json={"enabled": value}).status_code == 422
        assert client.get("/healthz").json()["shadow_enabled"] is True
