from fastapi import APIRouter, HTTPException, Query
from typing import Optional
from backend.database import get_db
from backend.query_helpers import fetch_all, literal_search

router = APIRouter()


@router.get("/")
async def get_targets(
    skip: int = Query(0, ge=0),
    limit: int = Query(60, ge=1, le=500),
    q: Optional[str] = None,
    status: Optional[str] = None,
):
    try:
        db = get_db()

        query = (
            db.table("v_target_summary")
            .select("*", count="exact")
            .order("linked_compounds_count", desc=True)
            .order("target_key")
            .range(skip, skip + limit - 1)
        )

        if q:
            safe_q = literal_search(q)
            query = query.or_(
                f"display_name.ilike.{safe_q},gene_name.ilike.{safe_q},target_external_id.ilike.{safe_q}"
            )

        if status in {"named", "unresolved"}:
            query = query.eq("target_status", status)

        result = query.execute()
        rows = result.data or []

        return {
            "data": rows,
            "count": len(rows),
            "total_count": result.count or len(rows),
            "skip": skip,
            "limit": limit,
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/{target_key}")
async def get_target_detail(target_key: str):
    try:
        db = get_db()

        summary_result = (
            db.table("v_target_summary")
            .select("*")
            .eq("target_key", target_key)
            .limit(1)
            .execute()
        )

        if not summary_result.data:
            raise HTTPException(status_code=404, detail="Target not found")

        summary = summary_result.data[0]

        # Do not read the raw association table with the privileged service key.
        # Match the same target-key semantics as v_target_summary: trimmed gene
        # label, falling back to the external identifier only if the gene is blank.
        key = str(summary.get("target_key") or target_key).strip(" ")
        value = literal_search(key)

        def source_query():
            return (
                db.table("v_compound_target")
                .select("*", count="exact")
                .or_(f"gene_name.ilike.{value},target_external_id.ilike.{value}")
                .order("interaction_id")
            )

        candidates = fetch_all(source_query)
        compound_links = [
            row for row in candidates
            if (str(row.get("gene_name") or "").strip(" ")
                or str(row.get("target_external_id") or "").strip(" ")) == key
        ]

        lincs_result = (
            db.table("lincs_signature_long")
            .select("feature_name,experiment_label,value")
            .eq("feature_name", target_key)
            .limit(100)
            .execute()
        )

        return {
            "summary": summary,
            "compound_links": compound_links,
            "lincs_rows": lincs_result.data or [],
            "association_note": "Source-reported links. A shared gene label can group multiple external proteins; target species and external IDs are retained. Association counts do not establish experimental or clinical validation.",
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
