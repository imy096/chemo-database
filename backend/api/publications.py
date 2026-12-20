from fastapi import APIRouter, HTTPException, Query
from typing import Optional, Literal
from backend.database import get_db
from backend.query_helpers import literal_search, fetch_all

router = APIRouter()
REFERENCE_VIEW = "v_reference_registry_review"
EVIDENCE_VIEW = "v_reference_evidence_review"
CitationStatus = Literal[
    "BIBLIOGRAPHIC_MATCH_SUPPORTED", "DOI_FORMAT_REVIEW", "REGISTRY_UPDATE_REVIEW",
    "RETRACTED_PUBLICATION", "BIBLIOGRAPHIC_REVIEW_REQUIRED",
    "REVIEW_REQUIRED_AFTER_SOURCE_CHANGE"
]

def fetch_reference_page(db, id_query, offset: int, limit: int):
    """Avoid sorting wide computed review rows under the public API timeout.

    The ID-only query applies every filter before pagination. Fetch the full
    current review rows by those exact IDs, in bounded batches, then restore
    their page order. No source metadata or review rule is changed.
    """
    page = id_query.order("reference_id").range(offset, offset + limit - 1).execute().data or []
    ids = [row["reference_id"] for row in page]
    if not ids:
        return []
    details = {}
    for start in range(0, len(ids), 50):
        batch = ids[start:start + 50]
        rows = db.table(REFERENCE_VIEW).select("*").in_("reference_id", batch).execute().data or []
        details.update((row["reference_id"], row) for row in rows)
    if len(set(ids)) != len(ids) or set(details) != set(ids):
        raise HTTPException(503, "Reference page changed during retrieval. Please retry.")
    return [details[ref_id] for ref_id in ids]


@router.get("/")
def list_publications(query: Optional[str] = None, year_from: Optional[int] = None,
                      year_to: Optional[int] = None, journal: Optional[str] = None,
                      citation_status: Optional[CitationStatus] = None,
                      limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    if year_from is not None and year_to is not None and year_from > year_to:
        raise HTTPException(422, "Start year must not exceed end year.")
    db = get_db()
    q = db.table(REFERENCE_VIEW).select("reference_id")
    filters = []
    if query:
        value = literal_search(query)
        fields = ("reference_id", "title", "authors", "doi", "registry_candidate_doi")
        filters.append("or(" + ",".join(f"{field}.ilike.{value}" for field in fields) + ")")
    if journal: filters.append(f"journal.ilike.{literal_search(journal)}")
    if filters: q = q.or_("and(" + ",".join(filters) + ")")
    if year_from is not None: q = q.gte("publication_year", year_from)
    if year_to is not None: q = q.lte("publication_year", year_to)
    if citation_status: q = q.eq("citation_status", citation_status)
    return fetch_reference_page(db, q, offset, limit)

@router.get("/stats/overview")
def get_publications_stats():
    rows = get_db().table("v_reference_review_summary").select("*").limit(1).execute().data
    if not rows:
        raise HTTPException(503, "Reviewed reference summary unavailable.")
    return rows[0]

@router.get("/evidence-review")
def get_retracted_evidence(link_kind: Literal["plant", "genus", "metabolite_family"],
                           entity_id: str = Query(..., min_length=1, max_length=250)):
    db = get_db()
    return fetch_all(lambda: db.table(EVIDENCE_VIEW).select("*", count="exact")
        .eq("link_kind", link_kind).eq("entity_id", entity_id)
        .eq("retracted_publication", True).order("reference_id").order("evidence_id").order("reference_index"))

@router.get("/pubmed/{pubmed_id}")
def get_publication_by_pubmed(pubmed_id: str):
    raise HTTPException(501, "PubMed identifiers are not stored for all references. Search by DOI, title or reference ID.")

@router.get("/{reference_id}/related-data")
def get_publication_related_data(reference_id: str):
    db = get_db()
    publication = get_publication(reference_id)
    # Retain links for provenance, not as endorsements of scientific claims.
    result = {"reference_id": reference_id, "citation_status": publication["citation_status"],
              "citation_note": publication["citation_note"],
              "retracted_publication": publication["retracted_publication"],
              "retraction_notice_url": publication["retraction_notice_url"]}
    for key, table in [("plant_evidence", "plant_attribute_reference_link"),
                       ("genus_evidence", "genus_attribute_reference_link"),
                       ("family_evidence", "v_metabolite_family_reference_resolved")]:
        result[key] = fetch_all(lambda t=table: db.table(t).select("*", count="exact").eq("reference_id", reference_id).order("reference_id"))
    return result

@router.get("/{reference_id}")
def get_publication(reference_id: str):
    result = get_db().table(REFERENCE_VIEW).select("*").eq("reference_id", reference_id).limit(1).execute()
    if not result.data: raise HTTPException(404, "Publication not found")
    return result.data[0]
