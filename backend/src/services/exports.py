import csv
import io

from src.database import pool
from src.domain.blind import tide_key
from src.domain.contract import PRIMARY_OUTPUT, RESOURCE
from src.enums import Verdict
from src.errors import Problem
from src.models import audit, blind as blind_model, datasets, reviews, runs
from src.models.blind import REVEAL_LOCK


def publication(run_id):
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        review = reviews.retrieve(conn, run_id)
        if review is None or review["verdict"] != Verdict.APPROVE:
            raise Problem(409, "release_not_approved", "Publication requires reviewer approval.")
        # 与盲测揭晓共用一把全局锁，保证烧潮登记与揭晓占用互不穿插。
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (REVEAL_LOCK,))
        # 公开发布即暴露实测高度与残差：整批潮次登记为已公开，之后混入任何盲测都不再算盲。
        dataset = datasets.retrieve(conn, run["dataset_id"])
        tide_ids = sorted({tide_key(row) for row in dataset["rows"]})
        inserted = blind_model.burn_tides(conn, tide_ids, "run_release", run_id)
        if inserted:
            audit.record(conn, run["created_by"], "blind_tides.burned_by_release", run_id,
                         {"dataset_id": str(run["dataset_id"]), "tides": inserted})
    return {
        "release_id": run_id,
        "resource": RESOURCE,
        "dataset_id": run["dataset_id"],
        "dataset_sha256": run["report"]["dataset_sha256"],
        "handoff": run["report"]["handoff"],
        "diagnostics": run["report"]["diagnostics"],
        "artifact": run["report"]["artifact"],
        "review": review,
    }


def render_csv(release):
    artifact = release["artifact"]
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=artifact["columns"])
    writer.writeheader()
    for row in artifact["records"]:
        # Untrusted sample IDs and categories must not become spreadsheet formulas.
        safe = {
            key: "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
            for key, value in row.items()
        }
        writer.writerow(safe)
    return buffer.getvalue()


def artifact_slice(run_id, mode, limit, offset):
    """Read a release's lineage and matching rows in their published order."""
    release = publication(run_id)
    artifact = release["artifact"]
    rows = artifact["records"]
    if mode == "review":
        rows = [row for row in rows if row["review"]]
    elif mode == "routine":
        rows = [row for row in rows if not row["review"]]
    return release, artifact["columns"], rows, rows[offset:offset + limit]


def view_metadata(release, total, offset):
    return {"run_id": release["release_id"], "dataset_sha256": release["dataset_sha256"],
            "action": release["handoff"]["action"], "total": total, "offset": offset}

def workflow_view(run_id, mode, limit, offset, selecting):
    """Project an approved encoding or calibrated representation onto a consumer schema."""
    release, columns, rows, page = artifact_slice(run_id, mode, limit, offset)
    requested = [field.strip() for field in selecting.split(",")] if selecting else columns
    if len(set(requested)) != len(requested) or any(field not in columns for field in requested):
        raise Problem(422, "unknown_projection_field", "Projection fields must be unique published columns.")
    selected = ["id", *(field for field in requested if field != "id")]
    return {**view_metadata(release, len(rows), offset), "columns": selected,
            "calibration": release["diagnostics"], "items": [{field: row[field] for field in selected} for row in page]}
