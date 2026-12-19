from fastapi import APIRouter, HTTPException, Query
from typing import Literal
import hashlib
import json
from backend.database import get_db
from backend.query_helpers import fetch_up_to, literal_search

router = APIRouter()


def normalize_text(value: str | None) -> str:
    return (value or "").strip().lower()


def score_band(score: float | int | None) -> str:
    if score is None:
        return "unknown"
    if score >= 800:
        return "high"
    if score >= 400:
        return "moderate"
    return "low"


def build_plant_compound_graph(rows: list[dict]) -> dict:
    plant_nodes = {}
    compound_nodes = {}
    edges = []
    seen_edges = set()

    for row in rows:
        plant_id = row.get("plant_id")
        plant_name = row.get("plant_name_raw") or plant_id
        compound_id = row.get("compound_id")
        compound_name = row.get("compound_name_raw") or compound_id

        if plant_id and plant_id not in plant_nodes:
            plant_nodes[plant_id] = {
                "id": plant_id,
                "label": plant_name,
                "type": "plant",
            }

        if compound_id and compound_id not in compound_nodes:
            compound_nodes[compound_id] = {
                "id": compound_id,
                "label": compound_name,
                "type": "compound",
            }

        if plant_id and compound_id:
            edge_key = (plant_id, compound_id)
            if edge_key not in seen_edges:
                seen_edges.add(edge_key)
                edges.append(
                    {
                        "source": plant_id,
                        "target": compound_id,
                        "type": "plant_compound",
                    }
                )

    nodes = list(plant_nodes.values()) + list(compound_nodes.values())

    return {
        "nodes": nodes,
        "edges": edges,
        "meta": {
            "node_count": len(nodes),
            "edge_count": len(edges),
            "plant_count": len(plant_nodes),
            "compound_count": len(compound_nodes),
        },
    }


def build_compound_target_graph(rows: list[dict]) -> dict:
    compound_nodes = {}
    target_nodes = {}
    edges = []
    seen_edges = set()

    for row in rows:
        compound_id = row.get("compound_id")
        compound_label = row.get("compound_name_raw") or compound_id

        target_label = row.get("gene_name") or row.get("target_external_id")
        target_external_id = row.get("target_external_id")
        score = row.get("score")
        action = row.get("action")
        mode = row.get("mode")

        if not compound_id or not target_label:
            continue

        target_id = f"target::{target_external_id}" if target_external_id else f"target::{row.get('gene_name')}::{row.get('target_species') or 'unknown'}"

        if compound_id not in compound_nodes:
            compound_nodes[compound_id] = {
                "id": compound_id,
                "label": compound_label,
                "type": "compound",
            }

        if target_id not in target_nodes:
            target_nodes[target_id] = {
                "id": target_id,
                "label": target_label,
                "type": "target",
                "target_external_id": target_external_id,
            }

        interaction_id = str(row.get("interaction_id") or "")
        if interaction_id.strip():
            # Match the audited SQL edge identifier.
            edge_id = hashlib.md5(f"ACPP:compound-target:{interaction_id}".encode("utf-8")).hexdigest()
        else:
            # Backward compatibility only; the promoted view has unique IDs.
            payload = json.dumps([compound_id, target_id, row.get("target_species"), score, action, mode],
                                 ensure_ascii=False, separators=(",", ":"), default=str)
            edge_id = hashlib.md5(("ACPP:legacy-target:" + payload).encode("utf-8")).hexdigest()
        if edge_id not in seen_edges:
            seen_edges.add(edge_id)
            edges.append(
                {
                    "edge_id": edge_id,
                    "interaction_id": interaction_id or None,
                    "source": compound_id,
                    "target": target_id,
                    "type": "compound_target",
                    "score": score,
                    "score_band": score_band(score),
                    "action": action,
                    "mode": mode,
                }
            )

    nodes = list(compound_nodes.values()) + list(target_nodes.values())

    return {
        "nodes": nodes,
        "edges": edges,
        "meta": {
            "node_count": len(nodes),
            "edge_count": len(edges),
            "compound_count": len(compound_nodes),
            "target_count": len(target_nodes),
        },
    }


def row_matches_exact_plant_compound(row: dict, query: str) -> bool:
    plant_id = normalize_text(row.get("plant_id"))
    plant_name = normalize_text(row.get("plant_name_raw"))
    compound_id = normalize_text(row.get("compound_id"))
    compound_name = normalize_text(row.get("compound_name_raw"))
    return query in {plant_id, plant_name, compound_id, compound_name}


def row_matches_partial_plant_compound(row: dict, query: str) -> bool:
    plant_id = normalize_text(row.get("plant_id"))
    plant_name = normalize_text(row.get("plant_name_raw"))
    compound_id = normalize_text(row.get("compound_id"))
    compound_name = normalize_text(row.get("compound_name_raw"))
    return (
        query in plant_id
        or query in plant_name
        or query in compound_id
        or query in compound_name
    )


def row_matches_exact_compound_target(row: dict, query: str) -> bool:
    compound_id = normalize_text(row.get("compound_id"))
    gene_name = normalize_text(row.get("gene_name"))
    target_external_id = normalize_text(row.get("target_external_id"))
    return query in {compound_id, normalize_text(row.get("compound_name_raw")), gene_name, target_external_id}


def row_matches_partial_compound_target(row: dict, query: str) -> bool:
    compound_id = normalize_text(row.get("compound_id"))
    gene_name = normalize_text(row.get("gene_name"))
    target_external_id = normalize_text(row.get("target_external_id"))
    return (
        query in compound_id
        or query in gene_name
        or query in target_external_id
    )


def collect_match_metadata_plant_compound(rows: list[dict], query: str) -> dict:
    matched_plant_labels = sorted(
        {
            row.get("plant_name_raw")
            for row in rows
            if row.get("plant_name_raw")
            and (
                query == normalize_text(row.get("plant_id"))
                or query == normalize_text(row.get("plant_name_raw"))
                or query in normalize_text(row.get("plant_id"))
                or query in normalize_text(row.get("plant_name_raw"))
            )
        }
    )

    matched_compound_labels = sorted(
        {
            row.get("compound_name_raw")
            for row in rows
            if row.get("compound_name_raw")
            and (
                query == normalize_text(row.get("compound_id"))
                or query == normalize_text(row.get("compound_name_raw"))
                or query in normalize_text(row.get("compound_id"))
                or query in normalize_text(row.get("compound_name_raw"))
            )
        }
    )

    return {
        "matched_plant_labels": matched_plant_labels,
        "matched_compound_labels": matched_compound_labels,
    }


def collect_match_metadata_compound_target(rows: list[dict], query: str) -> dict:
    matched_compound_labels = sorted(
        {
            row.get("compound_id")
            for row in rows
            if row.get("compound_id")
            and query in normalize_text(row.get("compound_id"))
        }
    )

    matched_target_labels = sorted(
        {
            row.get("gene_name") or row.get("target_external_id")
            for row in rows
            if (row.get("gene_name") or row.get("target_external_id"))
            and (
                query in normalize_text(row.get("gene_name"))
                or query in normalize_text(row.get("target_external_id"))
            )
        }
    )

    return {
        "matched_compound_labels": matched_compound_labels,
        "matched_target_labels": matched_target_labels,
    }


TARGET_COMPLETE_VIEW = "v_compound_target"
TARGET_FOCUSED_VIEW = "v_network_target_interactions_focused"

def missing_focused_view(exc: Exception) -> bool:
    code = str(getattr(exc, "code", "") or "")
    return code in {"PGRST205", "42P01"} and TARGET_FOCUSED_VIEW in str(exc)

def read_target_scope(scope: str, reader):
    if scope == "complete":
        return reader(TARGET_COMPLETE_VIEW), "complete", None
    try:
        return reader(TARGET_FOCUSED_VIEW), "focused", None
    except Exception as exc:
        if not missing_focused_view(exc):
            raise
        if scope == "focused":
            raise HTTPException(status_code=503, detail="The focused research network has not been activated.") from exc
        # Auto mode supports the pre-promotion deployment; it labels the actual
        # complete view and will use the focused view as soon as it is available.
        return reader(TARGET_COMPLETE_VIEW), "complete", "Focused view unavailable; displaying the complete association view."

@router.get("/graph")
async def get_knowledge_graph(
    mode: str = Query(default="plant_compound"),
    limit: int = Query(default=150, ge=20, le=1000),
    min_score: int = Query(default=400, ge=0, le=1000),
    scope: Literal["auto", "complete", "focused"] = "complete",
):
    try:
        db = get_db()

        if mode == "compound_target":
            def read_rows(view):
                return (
                    db.table(view)
                    .select("interaction_id,compound_id,compound_name_raw,target_external_id,target_species,gene_name,score,action,mode")
                    .gte("score", min_score)
                    .order("score", desc=True).order("interaction_id")
                    .limit(limit)
                    .execute()
                )
            result, actual_scope, scope_warning = read_target_scope(scope, read_rows)
            rows = result.data or []
            graph = build_compound_target_graph(rows)
            graph["meta"]["limit"] = limit
            graph["meta"]["mode"] = "global"
            graph["meta"]["graph_mode"] = "compound_target"
            graph["meta"]["min_score"] = min_score
            graph["meta"]["network_scope"] = actual_scope
            graph["meta"]["requested_scope"] = scope
            graph["meta"]["scope_warning"] = scope_warning
            graph["meta"]["description"] = (
                "Global mode samples source-reported compound-target associations by minimum STITCH score. "
                "Source confidence is not independent experimental validation."
            )
            return graph

        result = (
            db.table("plant_compound")
            .select("plant_id,plant_name_raw,compound_id,compound_name_raw")
            .limit(limit)
            .execute()
        )

        rows = result.data or []
        graph = build_plant_compound_graph(rows)
        graph["meta"]["limit"] = limit
        graph["meta"]["mode"] = "global"
        graph["meta"]["graph_mode"] = "plant_compound"
        graph["meta"]["description"] = (
            "Global mode shows a sample of plant-compound links based on the selected edge limit."
        )
        return graph

    except HTTPException:
        raise
    except Exception as e:
        print(f"/api/graph error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


def catalogue_exact_ids(db, q: str):
    """Resolve catalogue spelling variants to retained IDs before reading links.

    Association names are historical source text (for example, "Artemisia
    herba alba"), whereas the catalogue may use the accepted hyphenated name.
    We do not change any source association or infer new chemical identities.
    """
    query = normalize_text(q)
    value = literal_search(q.strip())
    matches = {}
    truncated = False
    for table, id_col, fields in [
        ("v_organism_taxonomy_review", "plant_id",
         ("plant_id", "plant_name_raw", "plant_name_normalized", "accepted_scientific_name")),
        ("compound", "compound_id",
         ("compound_id", "compound_name_raw", "compound_name_normalized")),
    ]:
        def factory():
            return (db.table(table).select(",".join(fields), count="exact")
                    .or_(",".join(f"{field}.ilike.{value}" for field in fields))
                    .order(id_col))
        rows, total = fetch_up_to(factory, 300)
        if total is not None and total > len(rows):
            truncated = True
        matches[id_col] = sorted({row[id_col] for row in rows if row.get(id_col)
                                  and any(normalize_text(row.get(field)) == query for field in fields)})
    return matches, truncated


def source_neighborhood(db, q: str, pool_limit: int):
    """Use the source ID rather than unstable association-name spelling."""
    ids, resolution_truncated = catalogue_exact_ids(db, q)
    populated = [(key, values) for key, values in ids.items() if values]
    if not populated:
        value = literal_search(q.strip())
        def query_factory():
            return (db.table("plant_compound").select("*", count="exact")
                    .or_(f"plant_id.ilike.{value},plant_name_raw.ilike.{value},compound_id.ilike.{value},compound_name_raw.ilike.{value}")
                    .order("plant_compound_id"))
        rows, total = fetch_up_to(query_factory, pool_limit)
        query = normalize_text(q)
        exact = [row for row in rows if row_matches_exact_plant_compound(row, query)]
        partial = [row for row in rows if row_matches_partial_plant_compound(row, query)]
        return exact or partial, total, "exact" if exact else "partial", resolution_truncated or (total is not None and total > len(rows)), ids

    # If a name is shared by multiple source entities, preserve every matching
    # source ID. Keep an explicit cap instead of implying incomplete results
    # are exhaustive. An association can match both plant and compound IDs.
    collected = {}
    counts = []
    truncated = resolution_truncated
    for id_col, values in populated:
        for start in range(0, len(values), 50):
            chunk = values[start:start+50]
            def factory():
                return (db.table("plant_compound").select("*", count="exact")
                        .in_(id_col, chunk).order("plant_compound_id"))
            rows, total = fetch_up_to(factory, pool_limit)
            counts.append(total)
            if total is not None and total > len(rows):
                truncated = True
            for row in rows:
                key = row.get("plant_compound_id")
                if not key:
                    raise HTTPException(503, "A plant-compound association has no source record ID.")
                collected[key] = row
    ordered = sorted(collected.values(), key=lambda row: str(row["plant_compound_id"]))
    if len(ordered) > pool_limit:
        truncated = True
    # A single side gives disjoint batches and an exact count. With both sides,
    # overlapping links make summed counts invalid.
    total = sum(counts) if len(populated) == 1 and all(n is not None for n in counts) else (len(ordered) if not truncated else None)
    return ordered[:pool_limit], total, "catalogue_id", truncated, ids


@router.get("/graph/focus")
async def get_focused_graph(
    q: str = Query(..., min_length=2),
    graph_mode: str = Query(default="plant_compound"),
    pool_limit: int = Query(default=3000, ge=100, le=10000),
    min_score: int = Query(default=400, ge=0, le=1000),
    scope: Literal["auto", "complete", "focused"] = "complete",
):
    try:
        db = get_db()
        query = normalize_text(q)

        if graph_mode == "compound_target":
            value = literal_search(q)
            def read_rows(view):
                def query_factory():
                    return (db.table(view)
                        .select("*", count="exact")
                        .or_(f"compound_id.ilike.{value},compound_name_raw.ilike.{value},gene_name.ilike.{value},target_external_id.ilike.{value}")
                        .gte("score", min_score).order("interaction_id"))
                return fetch_up_to(query_factory, pool_limit)
            (rows, total), actual_scope, scope_warning = read_target_scope(scope, read_rows)
            exact_rows = [row for row in rows if row_matches_exact_compound_target(row, query)]
            matched_rows = exact_rows if exact_rows else rows

            graph = build_compound_target_graph(matched_rows)
            graph["meta"]["limit"] = pool_limit
            graph["meta"]["mode"] = "focus"
            graph["meta"]["graph_mode"] = "compound_target"
            graph["meta"]["query"] = q
            graph["meta"]["query_normalized"] = query
            graph["meta"]["match_strategy"] = "exact" if exact_rows else "partial"
            graph["meta"]["matched_rows"] = len(matched_rows)
            graph["meta"]["candidate_rows"] = total
            graph["meta"]["truncated"] = total is not None and total > len(rows)
            graph["meta"]["min_score"] = min_score
            graph["meta"]["network_scope"] = actual_scope
            graph["meta"]["requested_scope"] = scope
            graph["meta"]["scope_warning"] = scope_warning
            graph["meta"]["description"] = (
                "Focus search shows direct source-reported compound-target associations within the selected network scope. "
                "Source confidence is not independent experimental validation."
            )
            graph["meta"].update(collect_match_metadata_compound_target(matched_rows, query))
            return graph

        matched_rows, total, strategy, truncated, resolved_ids = source_neighborhood(db, q, pool_limit)

        graph = build_plant_compound_graph(matched_rows)
        graph["meta"]["limit"] = pool_limit
        graph["meta"]["mode"] = "focus"
        graph["meta"]["graph_mode"] = "plant_compound"
        graph["meta"]["query"] = q
        graph["meta"]["query_normalized"] = query
        graph["meta"]["match_strategy"] = strategy
        graph["meta"]["matched_rows"] = len(matched_rows)
        graph["meta"]["candidate_rows"] = total
        graph["meta"]["truncated"] = truncated
        graph["meta"]["resolved_plant_ids"] = resolved_ids.get("plant_id", [])
        graph["meta"]["resolved_compound_ids"] = resolved_ids.get("compound_id", [])
        graph["meta"]["description"] = (
            "Focus mode shows the matched plant or compound and its direct plant-compound neighborhood."
        )
        graph["meta"].update(collect_match_metadata_plant_compound(matched_rows, query))
        if strategy == "catalogue_id":
            graph["meta"]["matched_plant_labels"] = sorted({row["plant_name_raw"] for row in matched_rows if row.get("plant_id") in resolved_ids.get("plant_id", []) and row.get("plant_name_raw")})
            graph["meta"]["matched_compound_labels"] = sorted({row["compound_name_raw"] for row in matched_rows if row.get("compound_id") in resolved_ids.get("compound_id", []) and row.get("compound_name_raw")})
        return graph

    except HTTPException:
        raise
    except Exception as e:
        print(f"/api/graph/focus error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
