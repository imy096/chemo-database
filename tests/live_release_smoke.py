"""ACPP controlled-release smoke test; public access only, no database mutations.

Run the checked-out FastAPI backend and built frontend on the loopback interface.
The caller supplies a Supabase publishable/legacy anon key, never a service key.
The test checks the real reviewed release, not a mocked database.
"""
import base64
import json
import os
import re
import sys
import time
from urllib.parse import quote
from pathlib import Path

import requests


def check(condition, label):
    if not condition:
        raise AssertionError(label)
    print(f"PASS: {label}", flush=True)


def verify_public_key():
    url = os.environ.get("SUPABASE_URL", "")
    key = os.environ.get("SUPABASE_KEY", "")
    if not re.fullmatch(r"https://[a-z0-9]+\.supabase\.co/?", url):
        raise RuntimeError("Set ACPP_SUPABASE_URL to the project's Supabase API URL.")
    if key.startswith("sb_publishable_"):
        return
    try:
        payload = key.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if claims.get("role") == "anon":
            return
    except Exception:
        pass
    raise RuntimeError("Set ACPP_SUPABASE_PUBLISHABLE_KEY to a publishable or anon key only; never a service-role or secret key.")


def get(path, **params):
    # Never log raw server error bodies (which may contain internal details).
    resp = requests.get("http://127.0.0.1:8000/api" + path, params=params, timeout=45)
    if resp.status_code != 200:
        # Export only safe error codes/classes, not raw server logs, response
        # bodies, headers, URLs containing data, or environment values.
        log_path = Path("/tmp/acpp-preview-api.log")
        if log_path.exists():
            log = log_path.read_text(errors="replace")
            codes = sorted(set(re.findall(r"['\"]code['\"]:\s*['\"]([0-9A-Z]{5}|PGRST[0-9]{3})['\"]", log)))
            classes = sorted(set(re.findall(r"^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):", log, re.MULTILINE)))
            print("Safe backend diagnostic:", {"sqlstate_or_postgrest_code": codes, "exception_class": classes}, flush=True)
        if path == "/publications/":
            probe_reference_view()
        raise AssertionError(f"GET {path}: HTTP {resp.status_code}; parameters: {sorted(params)}")
    return resp.json()


def probe_reference_view():
    """Read-only direct PostgREST probes; print no records or credentials."""
    from supabase import create_client
    db = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
    for label, columns, sort, size in (
        ("id-only ordered", "reference_id", True, 10),
        ("all fields single row", "*", False, 1),
        ("all fields ordered", "*", True, 10),
    ):
        start = time.monotonic()
        try:
            q = db.table("v_reference_registry_review").select(columns)
            if sort:
                q = q.order("reference_id")
            rows = q.limit(size).execute().data
            print(f"Direct probe {label}: rows={len(rows or [])}, seconds={time.monotonic()-start:.2f}", flush=True)
        except Exception as exc:
            code = str(getattr(exc, "code", ""))
            if not re.fullmatch(r"[0-9A-Z]{5}|PGRST[0-9]{3}", code):
                code = "unknown"
            print(f"Direct probe {label}: class={type(exc).__name__}, code={code}, seconds={time.monotonic()-start:.2f}", flush=True)


def wait_for_servers():
    for url in ("http://127.0.0.1:8000/api/health", "http://127.0.0.1:5173/"):
        for attempt in range(60):
            try:
                if requests.get(url, timeout=3).status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(1)
        else:
            raise RuntimeError(f"Preview unavailable: {url}")


def coverage_checks():
    started = time.monotonic()
    coverage = get("/analytics/coverage")
    check(coverage.get("total_plants") == 878 and coverage.get("total_compounds") == 5850 and
          coverage.get("total_plant_compound_links") == 9519, "coverage counts match the accepted release")
    expected = {
        "plants_without_compounds": 209,
        "plants_with_missing_taxonomy": 271,  # reviewed taxonomy, not legacy raw-field gap
        "partial_plant_attributes": 267,
        "compounds_without_toxicity": 5495,
        "compounds_with_missing_identifiers": 5807,
        "compounds_without_kegg": 5693,
        "compounds_without_omics": 5551,
        "compounds_with_geo_only_omics": 104,
        "compounds_with_lincs_only_omics": 124,
    }
    check(all(coverage["coverage"].get(k) == v for k, v in expected.items()),
          "all nine dashboard gaps match the SQL audit and reviewed taxonomy")
    print(f"Coverage first API request: {time.monotonic()-started:.2f}s", flush=True)
    gaps = get("/analytics/gaps")
    check(all(gaps["summary"].get(k+"_count") == v for k,v in expected.items()),
          "knowledge-gap report totals agree with coverage")
    check(all(len(gaps[k]) == min(v,500) for k,v in expected.items()),
          "knowledge-gap preview rows agree with exact totals and 500-row cap")
    check(all(r.get("compound_id") and r.get("missing_identifiers") for r in gaps["compounds_with_missing_identifiers"]),
          "identifier gap details retain IDs and missing layers")


def api_checks():
    coverage_checks()
    stats = get("/publications/stats/overview")
    expected = {
        "total_publications": 15703,
        "bibliographic_match_supported_records": 9975,
        "needs_review_records": 5720,
        "retracted_reference_records": 8,
        "direct_evidence_link_rows": 11868,
        "retracted_evidence_link_rows": 5,
    }
    check(all(stats.get(k) == v for k, v in expected.items()), "real reference summary agrees with committed audit")
    first, second = get("/publications/", limit=10), get("/publications/", limit=10, offset=10)
    check(len(first) == len(second) == 10 and
          not ({r["reference_id"] for r in first} & {r["reference_id"] for r in second}),
          "reference pagination returns distinct records")
    retracted = get("/publications/", citation_status="RETRACTED_PUBLICATION", limit=50)
    expected_ids = {"REF00826", "REF02781", "REF05202", "REF05230", "REF05238", "REF05248", "REF05273", "REF13731"}
    check({r["reference_id"] for r in retracted} == expected_ids and
          all(r["retracted_publication"] and r["retraction_notice_url"] for r in retracted),
          "retraction filter returns exactly the eight flagged records with notices")
    row = get("/publications/REF00826")
    check(row["retracted_publication"] and row["source_doi"] and row["title"].startswith("RETRACTED:"), "reference detail preserves source and warns")
    refs = get("/publications/", query="REF00826")
    check(len(refs) == 1 and refs[0]["reference_id"] == "REF00826", "reference ID search")
    year = get("/publications/", year_from=2018, year_to=2018, limit=20)
    check(bool(year) and all(r["publication_year"] == 2018 for r in year), "numeric year filters")
    combo = get("/publications/", journal="Molecules", query="Ferula", limit=20)
    check(bool(combo) and all("molecules" in str(r.get("journal", "")).lower() for r in combo),
          "combined literal search and journal filters")
    found = get("/search/", q="REF00826", entity_type="references")
    check(len(found["references"]) == 1 and found["references"][0]["retracted_publication"], "global citation search includes retraction")
    links = []
    for rid in expected_ids:
        related = get("/publications/" + rid + "/related-data")
        check(related["retracted_publication"], f"evidence provenance warning for {rid}")
        links.extend(("plant", x.get("plant_id")) for x in related["plant_evidence"] if x.get("plant_id"))
        links.extend(("genus", x.get("genus_name")) for x in related["genus_evidence"] if x.get("genus_name"))
    check(bool(links), "known retracted-source evidence has linked entities")
    kind, entity_id = links[0]
    warnings = get("/publications/evidence-review", link_kind=kind, entity_id=entity_id)
    check(bool(warnings) and all(x["retracted_publication"] for x in warnings), "entity-level evidence warning")
    for status, expected_count in (("REVIEWED_PLANT",603),("REVIEWED_NONPLANT",4),("UNRESOLVED",271)):
        result = get("/plants/", taxonomy_status=status, limit=20)
        check(result["total_count"] == expected_count and
              all(x["taxonomy_status"] == status for x in result["data"]), f"organism taxonomy filter {status}")
        if status == "UNRESOLVED":
            check(all(not x.get(k) for x in result["data"] for k in
                      ["accepted_scientific_name","tax_id","kingdom","phylum","class","order_name","family","genus","species"]),
                  "unresolved organism fields are not silently inferred")
    plant = get("/plants/PLANT_6385F5B614F2")
    check(plant["plant_id"] == "PLANT_6385F5B614F2" and bool(plant["compounds"]), "organism detail and compound associations")
    focus = get("/graph/focus", q=plant["plant_id"], graph_mode="plant_compound", pool_limit=3000)
    check(bool(focus["edges"]) and any(n["id"] == plant["plant_id"] for n in focus["nodes"]), "stable-ID graph focus")
    concepts = get("/therapeutics/concepts", limit=1)["data"]
    check(bool(concepts), "therapeutic concept catalogue")
    detail = get("/therapeutics/concepts/" + quote(concepts[0]["concept_normalized"], safe=""), plant_limit=1, evidence_limit=1)
    c = detail["coverage"]
    check(c["plant_rows_total"] >= c["plant_rows_returned"] and c["evidence_rows_total"] >= c["evidence_rows_returned"],
          "therapeutic preview reports real totals rather than page size")
    r = requests.get("http://127.0.0.1:8000/api/admin/submissions", timeout=25)
    check(r.status_code in (401,403), "anonymous access cannot read admin submissions")


def browser_checks():
    from playwright.sync_api import sync_playwright, expect

    # Playwright assertion timeouts are independent of page action timeouts.
    # The audited live API performs several bounded requests; wait for data,
    # not merely the initial loading state, with an explicit release ceiling.
    expect.set_options(timeout=45000)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.set_default_timeout(45000)
        page.goto("http://127.0.0.1:5173/publications", wait_until="domcontentloaded")
        expect(page.get_by_role("heading", name="Publications & References")).to_be_visible()
        expect(page.get_by_text("15,703", exact=True)).to_be_visible()
        expect(page.get_by_text("9,975", exact=True)).to_be_visible()
        expect(page.locator("article")).to_have_count(50)
        page.get_by_label("Citation status").select_option("RETRACTED_PUBLICATION")
        expect(page.locator("article")).to_have_count(8)
        expect(page.get_by_role("link", name="Publisher retraction notice")).to_have_count(8)
        page.get_by_placeholder("Title, authors, DOI or reference ID").fill("REF00826")
        expect(page.locator("article")).to_have_count(1)
        expect(page.get_by_text("REF00826", exact=True)).to_be_visible()
        print("PASS: built frontend displays real reference data, citation status and search", flush=True)
        page.goto("http://127.0.0.1:5173/plants", wait_until="domcontentloaded")
        expect(page.get_by_role("heading", name="Algerian Flora Explorer")).to_be_visible()
        page.locator("select:has(option[value='UNRESOLVED'])").select_option("UNRESOLVED")
        expect(page.get_by_text("Taxonomy unresolved", exact=True).first).to_be_visible()
        print("PASS: built frontend renders the real unresolved-taxonomy filter", flush=True)
        start = time.monotonic()
        page.goto("http://127.0.0.1:5173/collaborate/gaps", wait_until="domcontentloaded")
        expect(page.get_by_role("heading", name="Coverage & Knowledge Gaps")).to_be_visible()
        expect(page.get_by_text("5,850", exact=True).first).to_be_visible()
        expect(page.get_by_role("heading", name="Coverage Analysis")).to_be_visible()
        expect(page.get_by_text("Failed to load coverage or knowledge-gap data.", exact=True)).to_have_count(0)
        print(f"PASS: built frontend renders the reviewed coverage dashboard and knowledge gaps ({time.monotonic()-start:.2f}s)", flush=True)
        browser.close()


if __name__ == "__main__":
    verify_public_key()
    if "--check-config" not in sys.argv:
        wait_for_servers()
        api_checks()
        browser_checks()
        print("PASS: isolated real-data release smoke test completed", flush=True)
