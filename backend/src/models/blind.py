"""Persistence for blind harmonic-order panels and global burned tides."""
from uuid import uuid4

from psycopg.types.json import Jsonb


# 全局串行揭晓与发布烧潮，保证后揭晓者看到先揭晓者占用的潮次。
REVEAL_LOCK = 71929


PANEL_SUMMARY = ("id, dataset_id, candidates, holdout_ids, state, result, holdout_remaining, "
                 "suspended_reason, created_at, revealed_at")


def create_panel(conn, dataset_id, candidates, holdout_ids, actor, key):
    created = conn.execute(
        """INSERT INTO blind_panels(id,dataset_id,candidates,holdout_ids,created_by,request_key)
        VALUES (%s,%s,%s,%s,%s,%s)
        ON CONFLICT(created_by,request_key) DO NOTHING RETURNING id""",
        (uuid4(), dataset_id, candidates, holdout_ids, actor, key),
    ).fetchone()
    if created:
        return created["id"], True
    existing = conn.execute(
        "SELECT id FROM blind_panels WHERE created_by=%s AND request_key=%s", (actor, key),
    ).fetchone()
    return existing["id"], False


def retrieve(conn, panel_id, lock=False):
    statement = "SELECT * FROM blind_panels WHERE id=%s FOR UPDATE" if lock else "SELECT * FROM blind_panels WHERE id=%s"
    return conn.execute(statement, (panel_id,)).fetchone()


def latest(conn, state, limit, offset):
    if state is None:
        query = f"SELECT {PANEL_SUMMARY} FROM blind_panels"
        args = ()
    else:
        query = f"SELECT {PANEL_SUMMARY} FROM blind_panels WHERE state=%s"
        args = (state,)
    return conn.execute(
        query + " ORDER BY created_at DESC,id DESC LIMIT %s OFFSET %s", (*args, limit, offset),
    ).fetchall()


def burned_tides(conn):
    return {row["tide_id"] for row in conn.execute("SELECT tide_id FROM blind_burned_tides")}


def burn_tides(conn, tide_ids, source, reference_id):
    if not tide_ids:
        return 0
    column = "panel_id" if source == "panel_reveal" else "run_id"
    payload = [(tide_id, source, reference_id) for tide_id in tide_ids]
    return conn.execute(
        f"""INSERT INTO blind_burned_tides(tide_id,source,{column})
        SELECT tide_id, source, reference_id FROM unnest(%s::text[], %s::text[], %s::uuid[])
            AS incoming(tide_id, source, reference_id)
        ON CONFLICT(tide_id) DO NOTHING""",
        ([item[0] for item in payload], [item[1] for item in payload], [item[2] for item in payload]),
    ).rowcount


def mark_revealed(conn, panel_id, actor_id, result, scored_ids, remaining):
    conn.execute(
        """UPDATE blind_panels SET state='revealed', result=%s, holdout_remaining=%s,
        holdout_ids=%s, revealed_by=%s, revealed_at=now(), suspended_reason=NULL
        WHERE id=%s""",
        (Jsonb(result), remaining, scored_ids, actor_id, panel_id),
    )


def mark_suspended(conn, panel_id, reason, remaining):
    conn.execute(
        """UPDATE blind_panels SET state='suspended', suspended_reason=%s, holdout_remaining=%s,
        revealed_by=NULL, revealed_at=NULL, result=NULL WHERE id=%s""",
        (reason, remaining, panel_id),
    )
