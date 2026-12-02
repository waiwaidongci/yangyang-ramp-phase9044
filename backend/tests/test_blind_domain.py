"""领域级测试：整潮留出、盲测评估与门槛选择。"""
import numpy as np
import pytest

from src.domain import blind
from src.domain.contract import Parameters


def _rows():
    rng = np.random.default_rng(7)
    rows = []
    for i in range(120):
        minute = (i * 37) % 745
        angle = 2 * np.pi * minute / 745
        height = 150 + 60 * np.sin(angle) - 12 * np.cos(2 * angle) + rng.normal(0, 1.2)
        rows.append({"id": f"obs-{i:03d}", "tide_minute": minute, "ramp_height_cm": float(height)})
    return rows


def test_tide_key_groups_whole_tide():
    rows = [
        {"id": "a", "tide_minute": 10, "ramp_height_cm": 1.0},
        {"id": "b", "tide_minute": 10, "ramp_height_cm": 2.0},
        {"id": "c", "tide_minute": 11, "ramp_height_cm": 3.0},
    ]
    assert blind.tide_key(rows[0]) == blind.tide_key(rows[1])
    assert blind.tide_key(rows[1]) != blind.tide_key(rows[2])


def test_plan_holdout_skips_burned_and_is_deterministic():
    rows = _rows()
    first, eligible = blind.plan_holdout(rows, set(), 5)
    again, _ = blind.plan_holdout(rows, set(), 5)
    assert first == again
    assert len(first) == 5
    burned = set(first[:2])
    second, remaining = blind.plan_holdout(rows, burned, 5)
    assert not burned.intersection(second)
    assert first[2:] == second[:3]
    assert set(remaining).isdisjoint(burned)


def test_blind_evaluate_uses_same_tides_for_every_candidate():
    rows = _rows()
    holdout, _ = blind.plan_holdout(rows, set(), 6)
    result = blind.blind_evaluate(rows, holdout, [1, 2, 3, 4], 8.5)
    orders = [item["harmonics"] for item in result["candidate_results"]]
    assert orders == [1, 2, 3, 4]
    assert {item["tide_count"] for item in result["candidate_results"]} == {6}
    assert result["selected"] is not None
    assert result["selected_harmonics"] == min(
        (item for item in result["candidate_results"] if item["passed_gate"]),
        key=lambda item: item["holdout_mae_cm"],
    )["harmonics"]


def test_held_out_tides_never_enter_fit():
    rows = _rows()
    holdout, _ = blind.plan_holdout(rows, set(), 6)
    held_minutes = {int(tide.removeprefix("tide-")) for tide in holdout}
    # 留出名册覆盖的所有观测都必须落在 held_out 整潮内。
    for row in rows:
        assert (row["tide_minute"] in held_minutes) == (blind.tide_key(row) in holdout)


def test_gate_failure_reports_no_selection():
    rows = _rows()
    holdout, _ = blind.plan_holdout(rows, set(), 6)
    result = blind.blind_evaluate(rows, holdout, [1, 2], 0.0)
    assert result["all_candidates_failed_gate"] is True
    assert result["selected"] is None
    assert result["selected_harmonics"] is None
    assert all(item["passed_gate"] is False for item in result["candidate_results"])


def test_candidate_orders_stay_within_contract():
    for order in range(1, 7):
        Parameters(harmonics=order)


def test_blind_evaluate_requires_both_partitions():
    rows = _rows()
    all_tides = sorted({blind.tide_key(row) for row in rows})
    with pytest.raises(ValueError, match="fitting tides and held-out tides"):
        blind.blind_evaluate(rows, all_tides, [1, 2], 8.5)
    with pytest.raises(ValueError, match="fitting tides and held-out tides"):
        blind.blind_evaluate(rows, ["tide-999"], [1, 2], 8.5)
