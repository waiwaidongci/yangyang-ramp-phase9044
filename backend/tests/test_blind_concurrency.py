"""真并发压力：多线程同时揭晓，验证全局占用串行化与潮次不重样。"""
import threading
from uuid import uuid4

from src.services import blind_panels


def test_parallel_reveals_never_share_tides(client, auth_headers, fixture_dataset, conn):
    headers = auth_headers("analyst")
    panel_count = 5
    panels = []
    for _ in range(panel_count):
        response = client.post(
            "/api/blind-panels",
            json={"dataset_id": str(fixture_dataset["id"]), "candidates": [2, 3, 4], "holdout_tides": 6},
            headers={**headers, "Idempotency-Key": str(uuid4())},
        )
        assert response.status_code == 201
        panels.append(response.json()["id"])

    actor_id = conn.execute("SELECT created_by AS id FROM blind_panels LIMIT 1").fetchone()["id"]
    outcomes = []
    errors = []

    def worker(panel_id):
        try:
            # 直接走服务层，压真实连接池、advisory lock 与行锁。
            outcomes.append(blind_panels.reveal(panel_id, actor_id))
        except Exception as exc:  # noqa: BLE001 - 测试要捕获全部线程异常
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(panel_id,)) for panel_id in panels]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors, errors
    assert len(outcomes) == panel_count
    revealed = [item for item in outcomes if item["state"] == "revealed"]
    used = []
    for item in revealed:
        used.extend(item["result"]["scored_holdout_ids"])
    # 并发揭晓占用的潮次两两不重样。
    assert len(used) == len(set(used))
    burned = conn.execute("SELECT count(*) AS n FROM blind_burned_tides").fetchone()["n"]
    assert burned == len(revealed) * 6
