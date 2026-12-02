"""Blind panel workflow: register first, reveal later, never leak early."""
from src.database import pool
from src.domain import blind
from src.domain.contract import Parameters
from src.domain.decision import RULE
from src.enums import PanelState
from src.errors import Problem
from src.models import audit, blind as blind_model, datasets
from src.models.blind import REVEAL_LOCK


GATE_THRESHOLD = RULE["threshold"]


def _masked(panel):
    """揭晓前藏住盲测高度和成绩：sealed 面板永远不回 result。"""
    return {
        **panel,
        "result": panel["result"] if panel["state"] != PanelState.SEALED else None,
    }


def _validate_orders(candidates):
    orders = sorted(set(candidates))
    if len(orders) != len(candidates):
        raise Problem(422, "duplicate_candidates", "Candidate harmonic orders must be unique.")
    for order in orders:
        try:
            Parameters(harmonics=order)
        except ValueError:
            raise Problem(422, "invalid_harmonics", "Each candidate order must be between 1 and 6.") from None
    return orders


def register(data, actor_id, key):
    orders = _validate_orders(data.candidates)
    with pool.connection() as conn:
        dataset = datasets.retrieve(conn, data.dataset_id)
        if dataset is None:
            raise Problem(404, "dataset_missing", "Observation batch was not found.")
        burned = blind_model.burned_tides(conn)
        holdout, eligible = blind.plan_holdout(dataset["rows"], burned, data.holdout_tides)
        if len(holdout) < data.holdout_tides:
            raise Problem(
                422, "holdout_exhausted",
                f"Only {len(eligible)} unburned whole tides remain; {data.holdout_tides} are required.",
            )
        panel_id, created = blind_model.create_panel(conn, data.dataset_id, orders, holdout, actor_id, key)
        panel = blind_model.retrieve(conn, panel_id)
        if not created and (panel["candidates"] != orders or panel["dataset_id"] != data.dataset_id):
            raise Problem(409, "request_key_conflict", "Use a different idempotency key for this panel.")
        if created:
            audit.record(conn, actor_id, "blind_panel.registered", panel_id,
                         {"dataset_id": str(data.dataset_id), "candidates": orders,
                          "holdout_tides": len(holdout), "burned_tides": len(burned)})
    return _masked(panel)


def reveal(panel_id, actor_id):
    with pool.connection() as conn:
        # 全局串行揭晓，保证两班并发时后揭晓者看到先揭晓者占用的潮次。
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (REVEAL_LOCK,))
        panel = blind_model.retrieve(conn, panel_id, lock=True)
        if panel is None:
            raise Problem(404, "panel_missing", "Blind panel was not found.")
        if panel["state"] != PanelState.SEALED:
            # 已公布即用过：重试幂等回读，不再占用潮次。
            audit.record(conn, actor_id, "blind_panel.reveal_replayed", panel_id, {"state": panel["state"]})
            return _masked(panel)

        dataset = datasets.retrieve(conn, panel["dataset_id"])
        if dataset is None:
            raise Problem(404, "dataset_missing", "Observation batch was not found.")
        needed = len(panel["holdout_ids"])
        burned = blind_model.burned_tides(conn)
        scored, eligible = blind.plan_holdout(dataset["rows"], burned, needed)

        if len(scored) < needed:
            reason = (
                f"Only {len(eligible)} unburned whole tides remain after the concurrent reveal; "
                f"the panel needs {needed}. The panel is suspended pending new tides."
            )
            blind_model.mark_suspended(conn, panel_id, reason, len(eligible))
            audit.record(conn, actor_id, "blind_panel.suspended", panel_id,
                         {"remaining_tides": len(eligible), "required_tides": needed})
            return _masked(blind_model.retrieve(conn, panel_id))

        result = blind.blind_evaluate(dataset["rows"], scored, panel["candidates"], GATE_THRESHOLD)
        result["scored_holdout_ids"] = scored
        result["replaced_holdout_ids"] = sorted(set(panel["holdout_ids"]) - set(scored))
        # 成绩一公布，所用潮次立即登记为已公开；与结果同事务提交。
        blind_model.burn_tides(conn, scored, "panel_reveal", panel_id)
        blind_model.mark_revealed(conn, panel_id, actor_id, result, scored, len(eligible) - len(scored))
        audit.record(conn, actor_id, "blind_panel.revealed", panel_id, {
            "scored_tides": len(scored),
            "selected_harmonics": result["selected_harmonics"],
            "all_candidates_failed_gate": result["all_candidates_failed_gate"],
        })
        return _masked(blind_model.retrieve(conn, panel_id))


def detail(panel_id):
    with pool.connection() as conn:
        panel = blind_model.retrieve(conn, panel_id)
    if panel is None:
        raise Problem(404, "panel_missing", "Blind panel was not found.")
    return _masked(panel)


def list_panels(state, limit, offset):
    with pool.connection() as conn:
        panels = blind_model.latest(conn, state.value if state else None, limit, offset)
    return [_masked(panel) for panel in panels]
