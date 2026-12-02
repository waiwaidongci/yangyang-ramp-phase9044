"""Blind harmonic-order selection.

候选阶数先登记，再用同一批整潮留出潮次比较误差；揭晓前不保存任何实测高度或
逐潮成绩。每个潮次按 tide_minute 归一为一个整潮（0..744），拟合避开整潮。
"""
import numpy as np

from src.domain.algorithm import PERIOD_MINUTES, harmonic_matrix
from src.domain.decision import RULE
from src.domain.numeric import number


def tide_key(row):
    """整潮标识：同一潮相分钟的全部观测属于同一潮次。"""
    return f"tide-{row['tide_minute']:03d}"


def plan_holdout(rows, burned, take):
    """按潮相排序的整潮留出名册，已公开潮次一律跳过。"""
    tides = {}
    for row in rows:
        tides.setdefault(tide_key(row), row["tide_minute"])
    eligible = sorted(
        (tide for tide, minute in tides.items() if tide not in burned),
        key=lambda tide: (tides[tide], tide),
    )
    return eligible[:take], sorted(eligible)


def blind_evaluate(rows, holdout_ids, orders, threshold):
    """对全部候选阶数用同一批整潮留出名册重评，揭晓前不得调用本函数。

    拟合只使用不在留出名册内的整潮，逐潮绝对误差按整潮内观测汇总，
    成绩为各留潮 MAE 的等权平均（每潮一票，避免大潮观测多就权重大）。
    """
    holdout = set(holdout_ids)
    keys = np.asarray([tide_key(row) for row in rows])
    minute = np.asarray([row["tide_minute"] for row in rows], dtype=float)
    height = np.asarray([row["ramp_height_cm"] for row in rows], dtype=float)
    train_mask = np.asarray([key not in holdout for key in keys])
    held_mask = ~train_mask
    if not train_mask.any() or not held_mask.any():
        raise ValueError("Blind panel needs both fitting tides and held-out tides.")

    results = []
    for order in orders:
        design = harmonic_matrix(minute, order)
        coefficients, _, rank, _ = np.linalg.lstsq(
            design[train_mask], height[train_mask], rcond=None,
        )
        if rank != design.shape[1]:
            raise ValueError("Insufficient independent tidal phases for the configured harmonics.")
        expected = np.sum(design * coefficients, axis=1)
        residual = np.abs(height - expected)
        tide_errors = {key: [] for key in holdout}
        for index, key in enumerate(keys):
            if key in tide_errors:
                tide_errors[key].append(residual[index])
        # 每潮一票等权平均，观测多的大潮不会支配成绩。
        tide_mae = {key: float(np.mean(values)) for key, values in tide_errors.items()}
        mae = float(np.mean(list(tide_mae.values())))
        results.append({
            "harmonics": order,
            "holdout_mae_cm": number(mae),
            "threshold_cm": threshold,
            "passed_gate": bool(mae <= threshold),
            "tide_count": len(tide_mae),
            "observation_count": int(held_mask.sum()),
        })

    eligible = [item for item in results if item["passed_gate"]]
    chosen = min(eligible, key=lambda item: (item["holdout_mae_cm"], item["harmonics"])) if eligible else None
    return {
        "metric": RULE["metric"],
        "operator": RULE["operator"],
        "threshold_cm": threshold,
        "period_minutes": PERIOD_MINUTES,
        "candidate_results": results,
        "selected": chosen,
        "selected_harmonics": chosen["harmonics"] if chosen else None,
        "all_candidates_failed_gate": chosen is None,
    }
