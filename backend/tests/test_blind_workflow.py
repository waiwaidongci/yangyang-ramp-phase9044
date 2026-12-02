"""端到端工作流：盲测登记、揭晓、并发占用、挂起与发布烧潮。"""
from uuid import uuid4

from src.services.compute import process_one


def _register(client, headers, dataset_id, candidates=(2, 3, 4), holdout_tides=6, key=None):
    payload = {"dataset_id": str(dataset_id), "candidates": list(candidates), "holdout_tides": holdout_tides}
    head = {**headers, "Idempotency-Key": key or str(uuid4())}
    return client.post("/api/blind-panels", json=payload, headers=head)


def test_register_seals_results_and_hides_blind_scores(client, auth_headers, fixture_dataset):
    headers = auth_headers("analyst")
    response = _register(client, headers, fixture_dataset["id"])
    assert response.status_code == 201, response.text
    panel = response.json()
    assert panel["state"] == "sealed"
    assert panel["result"] is None
    assert panel["suspended_reason"] is None
    assert len(panel["holdout_ids"]) == 6
    # 揭晓前列表面同样藏分：只回 None，绝不回成绩。
    listing = client.get("/api/blind-panels", headers=headers).json()
    assert all(item["state"] == "sealed" and item["result"] is None for item in listing)
    detail = client.get(f"/api/blind-panels/{panel['id']}", headers=headers).json()
    assert detail["result"] is None


def test_reveal_publishes_scores_once_and_replay_is_idempotent(client, auth_headers, fixture_dataset, conn):
    headers = auth_headers("analyst")
    panel = _register(client, headers, fixture_dataset["id"]).json()
    scored = panel["holdout_ids"]

    reveal = client.post(f"/api/blind-panels/{panel['id']}/reveal", headers=headers)
    assert reveal.status_code == 200, reveal.text
    revealed = reveal.json()
    assert revealed["state"] == "revealed"
    result = revealed["result"]
    assert result["scored_holdout_ids"] == scored
    assert len(result["candidate_results"]) == 3
    assert {item["harmonics"] for item in result["candidate_results"]} == {2, 3, 4}
    assert result["selected"]["passed_gate"] is True
    best = min((item for item in result["candidate_results"] if item["passed_gate"]),
               key=lambda item: item["holdout_mae_cm"])
    assert result["selected_harmonics"] == best["harmonics"]
    assert result["threshold_cm"] == 8.5
    # 盲测成绩不保留逐潮误差或任何实测高度。
    assert all("tide_mae" not in item and "height" not in item for item in result["candidate_results"])

    burned = {row["tide_id"] for row in conn.execute("SELECT tide_id FROM blind_burned_tides")}
    assert burned == set(scored)

    # 重试不重复占用潮次：第二次揭晓幂等回读，潮次表不增加。
    replay = client.post(f"/api/blind-panels/{panel['id']}/reveal", headers=headers)
    assert replay.status_code == 200
    assert replay.json()["result"]["scored_holdout_ids"] == scored
    assert conn.execute("SELECT count(*) AS n FROM blind_burned_tides").fetchone()["n"] == len(scored)


def test_concurrent_reveals_use_disjoint_tides_and_second_reevaluates(client, auth_headers, fixture_dataset, conn):
    headers = auth_headers("analyst")
    first = _register(client, headers, fixture_dataset["id"], key=str(uuid4())).json()
    second = _register(client, headers, fixture_dataset["id"], key=str(uuid4())).json()
    assert first["holdout_ids"] == second["holdout_ids"]

    r1 = client.post(f"/api/blind-panels/{first['id']}/reveal", headers=headers).json()
    r2 = client.post(f"/api/blind-panels/{second['id']}/reveal", headers=headers).json()

    assert r1["state"] == "revealed"
    assert r2["state"] == "revealed"
    tides1 = set(r1["result"]["scored_holdout_ids"])
    tides2 = set(r2["result"]["scored_holdout_ids"])
    assert tides1.isdisjoint(tides2)
    # 后揭晓的一班对全部候选在剩余潮次上重评。
    assert [item["harmonics"] for item in r2["result"]["candidate_results"]] == [2, 3, 4]
    assert all(item["tide_count"] == 6 for item in r2["result"]["candidate_results"])
    assert r2["result"]["replaced_holdout_ids"] == sorted(tides1)
    assert conn.execute("SELECT count(*) AS n FROM blind_burned_tides").fetchone()["n"] == 12


def test_suspend_when_remaining_tides_run_out(client, auth_headers, fixture_dataset, conn):
    headers = auth_headers("analyst")
    # 登记本身不烧潮：四个面板各要 60 个整潮，而数据集只有 180 个独立整潮。
    panels = [_register(client, headers, fixture_dataset["id"], holdout_tides=60, key=str(uuid4())).json()
              for _ in range(4)]
    for panel in panels[:3]:
        assert client.post(f"/api/blind-panels/{panel['id']}/reveal", headers=headers).status_code == 200
    assert conn.execute("SELECT count(*) AS n FROM blind_burned_tides").fetchone()["n"] == 180

    response = client.post(f"/api/blind-panels/{panels[3]['id']}/reveal", headers=headers)
    assert response.status_code == 200
    suspended = response.json()
    assert suspended["state"] == "suspended"
    assert suspended["result"] is None
    assert "unburned whole tides remain" in suspended["suspended_reason"]
    # 挂起不占用潮次：烧潮表仍只有前三个面板的 180 个。
    assert conn.execute("SELECT count(*) AS n FROM blind_burned_tides").fetchone()["n"] == 180
    listing = client.get("/api/blind-panels?state=suspended", headers=headers).json()
    assert len(listing) == 1


def test_burned_tides_are_never_offered_to_new_panels(client, auth_headers, fixture_dataset, conn):
    headers = auth_headers("analyst")
    first = _register(client, headers, fixture_dataset["id"], key=str(uuid4())).json()
    client.post(f"/api/blind-panels/{first['id']}/reveal", headers=headers)
    burned = {row["tide_id"] for row in conn.execute("SELECT tide_id FROM blind_burned_tides")}
    second = _register(client, headers, fixture_dataset["id"], key=str(uuid4())).json()
    assert set(second["holdout_ids"]).isdisjoint(burned)


def test_burned_tides_apply_across_datasets(client, auth_headers, fixture_dataset, conn):
    headers = auth_headers("analyst")
    first = _register(client, headers, fixture_dataset["id"], holdout_tides=10, key=str(uuid4())).json()
    client.post(f"/api/blind-panels/{first['id']}/reveal", headers=headers)
    burned = {row["tide_id"] for row in conn.execute("SELECT tide_id FROM blind_burned_tides")}

    # 第二个数据集故意复用部分相同潮相分钟，即相同整潮标识。
    overlap_minutes = sorted({int(tide.removeprefix("tide-")) for tide in burned})[:8]
    rows = [
        {"id": f"other-{i:03d}", "tide_minute": overlap_minutes[i % len(overlap_minutes)],
         "ramp_height_cm": 120.0 + (i % 40)}
        for i in range(40)
    ]
    other = client.post(
        "/api/ramp-cycles",
        json={"name": "shared-tides.csv", "rows": rows},
        headers=headers,
    )
    assert other.status_code == 201, other.text
    other_id = other.json()["id"]
    panel = _register(client, headers, other_id, holdout_tides=8, key=str(uuid4()))
    # 该数据集的整潮全部已在别批公开，盲测直接缺样。
    assert panel.status_code == 422
    assert panel.json()["code"] == "holdout_exhausted"


def test_release_burns_whole_dataset_tides(client, auth_headers, fixture_dataset, conn):
    analyst = auth_headers("analyst")
    reviewer = auth_headers("reviewer")
    run = client.post("/api/runs", json={"dataset_id": str(fixture_dataset["id"]),
                                         "parameters": {"harmonics": 3}}, headers=analyst)
    assert run.status_code == 202, run.text
    run_id = run.json()["id"]
    assert process_one() is True

    detail = client.get(f"/api/runs/{run_id}", headers=analyst).json()
    assert detail["state"] == "succeeded"
    # 发布前未烧潮。
    assert conn.execute("SELECT count(*) AS n FROM blind_burned_tides").fetchone()["n"] == 0
    review = client.put(f"/api/runs/{run_id}/review", headers=reviewer,
                        json={"verdict": "approve", "note": "盲测门槛通过，准许发布。"})
    assert review.status_code == 200, review.text
    release = client.get(f"/api/runs/{run_id}/release", headers=analyst)
    assert release.status_code == 200, release.text

    from src.domain.blind import tide_key
    from src.models import datasets
    dataset = datasets.retrieve(conn, fixture_dataset["id"])
    expected = {tide_key(row) for row in dataset["rows"]}
    burned = {row["tide_id"] for row in conn.execute(
        "SELECT tide_id FROM blind_burned_tides WHERE source='run_release'")}
    assert burned == expected

    # 已公开潮次的数据集再登记盲测会直接缺样报错。
    exhausted = _register(client, analyst, fixture_dataset["id"], holdout_tides=1, key=str(uuid4()))
    assert exhausted.status_code == 422
    assert exhausted.json()["code"] == "holdout_exhausted"


def test_register_idempotency_key_conflicts_are_rejected(client, auth_headers, fixture_dataset):
    headers = auth_headers("analyst")
    key = str(uuid4())
    first = _register(client, headers, fixture_dataset["id"], candidates=(1, 2), key=key)
    assert first.status_code == 201
    same_key = _register(client, headers, fixture_dataset["id"], candidates=(3, 4), key=key)
    assert same_key.status_code == 409
    assert same_key.json()["code"] == "request_key_conflict"
    replayed = _register(client, headers, fixture_dataset["id"], candidates=(1, 2), key=key)
    assert replayed.status_code == 201
    assert replayed.json()["id"] == first.json()["id"]


def test_reader_cannot_register_or_reveal(client, auth_headers, fixture_dataset):
    reader = auth_headers("reader")
    response = _register(client, reader, fixture_dataset["id"])
    assert response.status_code == 403
    panel = _register(client, auth_headers("analyst"), fixture_dataset["id"]).json()
    assert client.post(f"/api/blind-panels/{panel['id']}/reveal", headers=reader).status_code == 403


def test_invalid_candidates_rejected(client, auth_headers, fixture_dataset):
    headers = auth_headers("analyst")
    bad_duplicate = _register(client, headers, fixture_dataset["id"], candidates=(2, 2, 3), key=str(uuid4()))
    assert bad_duplicate.status_code == 422
    bad_range = client.post(
        "/api/blind-panels",
        json={"dataset_id": str(fixture_dataset["id"]), "candidates": [1, 9], "holdout_tides": 4},
        headers={**headers, "Idempotency-Key": str(uuid4())},
    )
    assert bad_range.status_code == 422
