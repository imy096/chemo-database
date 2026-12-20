from fastapi import APIRouter, HTTPException
from backend.database import get_db
from backend.api.plants import REVIEWED_ORGANISMS, reviewed_taxonomy_for_rows

router = APIRouter()


def safe_exact_count(db, table_name: str, id_column: str) -> int:
    try:
        result = db.table(table_name).select(id_column, count="exact", head=True).execute()
        if result.count is None:
            raise RuntimeError("The source did not return an exact count")
        return result.count
    except Exception as e:
        print(f"Exact count failed for {table_name}.{id_column}: {e}")
        raise HTTPException(status_code=503, detail=f"The count for {table_name} is unavailable; it has not been replaced with zero.")


def taxonomy_review_counts(db):
    total = safe_exact_count(db, REVIEWED_ORGANISMS, "plant_id")
    counts = {}
    for status in ("REVIEWED_PLANT", "REVIEWED_NONPLANT"):
        result = db.table(REVIEWED_ORGANISMS).select("plant_id", count="exact", head=True).eq("taxonomy_status", status).execute()
        if result.count is None:
            raise HTTPException(503, "Taxonomy review count unavailable.")
        counts[status] = result.count
    return {"organism_source_records": total, "reviewed_plant_records": counts["REVIEWED_PLANT"],
            "reviewed_nonplant_records": counts["REVIEWED_NONPLANT"],
            "taxonomy_unresolved_records": total - sum(counts.values())}


def safe_rpc_rows(db, function_name: str, limit: int | None = None) -> list:
    def query_factory():
        query = db.rpc(function_name)
        if limit is not None:
            query = query.limit(limit)
        return query
    return _read_with_timeout_retry(query_factory, function_name).data or []


# These exact groups are also verified in the guarded database migration.
# The legacy summary view is a UNION ALL of fixed category branches, so a
# category filter restricts the work to the required branch(es).
GAP_SUMMARY_GROUPS = (
    ("plants_without_compounds", "plants_with_missing_taxonomy", "partial_plant_attributes"),
    ("compounds_without_toxicity",),
    ("compounds_without_kegg",),
    ("compounds_without_omics", "compounds_with_geo_only_omics", "compounds_with_lincs_only_omics"),
    ("compounds_with_missing_identifiers",),
)


def _read_with_timeout_retry(query_factory, label: str):
    """One bounded recovery attempt for a cancelled, read-only DB query."""
    for attempt in range(2):
        try:
            return query_factory().execute()
        except Exception as exc:
            code = str(getattr(exc, "code", ""))
            if code == "57014" and attempt == 0:
                print(f"Coverage {label}: SQLSTATE 57014; retrying once")
                continue
            print(f"Coverage {label}: unavailable ({type(exc).__name__})")
            raise HTTPException(status_code=503, detail=f"The coverage report {label} is temporarily unavailable.") from exc


def safe_gap_summary_map(db) -> dict[str, int]:
    counts = {}
    for keys in GAP_SUMMARY_GROUPS:
        result = _read_with_timeout_retry(
            lambda: db.table("v_gap_priority_summary").select("gap_type,record_count").in_("gap_type", list(keys)),
            keys[0]
        )
        rows = result.data or []
        part = {}
        for row in rows:
            key, value = row.get("gap_type"), row.get("record_count")
            if key not in keys or key in part or type(value) is not int or value < 0:
                raise HTTPException(503, "Coverage summary contains invalid or duplicate counts.")
            part[key] = value
        if set(part) != set(keys):
            raise HTTPException(503, "Coverage summary is incomplete. Missing categories have not been counted as zero.")
        counts.update(part)
    return counts


@router.get("/coverage")
async def get_coverage_stats():
    try:
        db = get_db()

        taxonomy_counts = taxonomy_review_counts(db)
        total_plants = taxonomy_counts["organism_source_records"]
        total_compounds = safe_exact_count(db, "compound", "compound_id")
        total_plant_compound_links = safe_exact_count(
            db, "plant_compound", "plant_compound_id"
        )

        gap_counts = safe_gap_summary_map(db)

        plants_without_compounds = gap_counts["plants_without_compounds"]
        partial_plant_attributes = gap_counts["partial_plant_attributes"]
        compounds_without_toxicity = gap_counts["compounds_without_toxicity"]
        compounds_with_missing_identifiers = gap_counts["compounds_with_missing_identifiers"]
        compounds_without_kegg = gap_counts["compounds_without_kegg"]
        compounds_without_omics = gap_counts["compounds_without_omics"]
        compounds_with_geo_only_omics = gap_counts["compounds_with_geo_only_omics"]
        compounds_with_lincs_only_omics = gap_counts["compounds_with_lincs_only_omics"]

        plants_with_missing_taxonomy = taxonomy_counts["taxonomy_unresolved_records"]
        coverage = {
            "plants_with_compounds": max(total_plants - plants_without_compounds, 0),
            "plants_without_compounds": plants_without_compounds,
            "plants_with_complete_taxonomy": max(
                total_plants - plants_with_missing_taxonomy, 0
            ),
            "plants_with_missing_taxonomy": plants_with_missing_taxonomy,
            "plants_with_complete_core_attributes": max(
                total_plants - partial_plant_attributes, 0
            ),
            "partial_plant_attributes": partial_plant_attributes,
            "compounds_with_toxicity": max(
                total_compounds - compounds_without_toxicity, 0
            ),
            "compounds_without_toxicity": compounds_without_toxicity,
            "compounds_with_complete_identifiers": max(
                total_compounds - compounds_with_missing_identifiers, 0
            ),
            "compounds_with_missing_identifiers": compounds_with_missing_identifiers,
            "compounds_with_kegg": max(total_compounds - compounds_without_kegg, 0),
            "compounds_without_kegg": compounds_without_kegg,
            "compounds_with_omics": max(total_compounds - compounds_without_omics, 0),
            "compounds_without_omics": compounds_without_omics,
            "compounds_with_geo_only_omics": compounds_with_geo_only_omics,
            "compounds_with_lincs_only_omics": compounds_with_lincs_only_omics,
        }

        return {
            "total_plants": total_plants,
            **taxonomy_counts,
            "total_compounds": total_compounds,
            "total_plant_compound_links": total_plant_compound_links,
            "endemic_plants": 0,
            "coverage": coverage,
        }

    except HTTPException:
        raise
    except Exception as exc:
        print(f"Analytics request failed ({type(exc).__name__})")
        raise HTTPException(status_code=503, detail="The requested analytics are temporarily unavailable.") from exc


@router.get("/gaps")
async def get_knowledge_gaps():
    try:
        db = get_db()

        gap_counts = safe_gap_summary_map(db)

        plants_without_compounds = safe_rpc_rows(
            db, "get_plants_without_compounds_report", limit=500
        )
        taxonomy_counts = taxonomy_review_counts(db)
        plants_with_missing_taxonomy = db.table(REVIEWED_ORGANISMS).select("*").in_("taxonomy_status", ["UNRESOLVED", "REVIEW_REQUIRED_AFTER_CHANGE"]).order("plant_id").limit(500).execute().data or []
        plants_without_compounds = reviewed_taxonomy_for_rows(db, plants_without_compounds)
        partial_plant_attributes = safe_rpc_rows(
            db, "get_partial_plant_attributes_report", limit=500
        )
        compounds_without_toxicity = safe_rpc_rows(
            db, "get_compounds_without_toxicity_report", limit=500
        )
        compounds_with_missing_identifiers = safe_rpc_rows(
            db, "get_compounds_with_missing_identifiers_report", limit=500
        )
        compounds_without_kegg = safe_rpc_rows(
            db, "get_compounds_without_kegg_report", limit=500
        )
        compounds_without_omics = safe_rpc_rows(
            db, "get_compounds_without_omics_report", limit=500
        )
        compounds_with_geo_only_omics = safe_rpc_rows(
            db, "get_compounds_with_geo_only_omics_report", limit=500
        )
        compounds_with_lincs_only_omics = safe_rpc_rows(
            db, "get_compounds_with_lincs_only_omics_report", limit=500
        )

        summary = {key + "_count": value for key, value in gap_counts.items()}

        summary["plants_with_missing_taxonomy_count"] = taxonomy_counts["taxonomy_unresolved_records"]
        partial_plant_attributes = reviewed_taxonomy_for_rows(db, partial_plant_attributes)
        return {
            "summary": summary,
            "plants_without_compounds": plants_without_compounds,
            "plants_with_missing_taxonomy": plants_with_missing_taxonomy,
            "partial_plant_attributes": partial_plant_attributes,
            "compounds_without_toxicity": compounds_without_toxicity,
            "compounds_with_missing_identifiers": compounds_with_missing_identifiers,
            "compounds_without_kegg": compounds_without_kegg,
            "compounds_without_omics": compounds_without_omics,
            "compounds_with_geo_only_omics": compounds_with_geo_only_omics,
            "compounds_with_lincs_only_omics": compounds_with_lincs_only_omics,
        }

    except HTTPException:
        raise
    except Exception as exc:
        print(f"Analytics request failed ({type(exc).__name__})")
        raise HTTPException(status_code=503, detail="The requested analytics are temporarily unavailable.") from exc


@router.get("/stats")
async def get_database_stats():
    try:
        db = get_db()

        taxonomy_counts = taxonomy_review_counts(db)
        return {
            "plant_taxon": taxonomy_counts["organism_source_records"],
            **taxonomy_counts,
            "compound": safe_exact_count(db, "compound", "compound_id"),
            "target": safe_exact_count(db, "v_target_summary", "target_key"),
            "reference_records": safe_exact_count(db, "reference", "reference_id"),
            "plant_compound": safe_exact_count(
                db, "plant_compound", "plant_compound_id"
            ),
            "plant_attribute_evidence": safe_exact_count(
                db, "plant_attribute_evidence", "evidence_id"
            ),
            "geo_molecule_mentions": safe_exact_count(
                db, "geo_molecule_mentions", "compound_id"
            ),
            "lincs_compound_map": safe_exact_count(
                db, "lincs_compound_map", "compound_id"
            ),
            "compound_toxicity_clean": safe_exact_count(
                db, "compound_toxicity_clean", "compound_id"
            ),
        }

    except HTTPException:
        raise
    except Exception as exc:
        print(f"Analytics request failed ({type(exc).__name__})")
        raise HTTPException(status_code=503, detail="The requested analytics are temporarily unavailable.") from exc


@router.get("/regions")
async def get_region_distribution():
    try:
        db = get_db()
        result = db.rpc("get_plants_by_region").execute()
        return {"data": result.data or []}

    except HTTPException:
        raise
    except Exception as exc:
        print(f"Analytics request failed ({type(exc).__name__})")
        raise HTTPException(status_code=503, detail="The requested analytics are temporarily unavailable.") from exc
