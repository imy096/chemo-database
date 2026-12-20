import unittest
from types import SimpleNamespace
from unittest.mock import patch
from fastapi import HTTPException
from backend.api import publications, search

class Query:
    def __init__(self, db, table):
        self.db, self.table = db, table
        self.filters, self.calls = [], []
        self.count = False
        self.start, self.end = 0, None
        self.ids, self.columns, self.sort_key = None, "*", None
    def select(self, *args, **kwargs):
        self.count = kwargs.get("count") == "exact"
        self.columns = args[0] if args else "*"
        return self
    def eq(self, k, v): self.filters.append((k,v)); return self
    def gte(self, k, v): self.calls.append(("gte",k,v)); return self
    def lte(self, k, v): self.calls.append(("lte",k,v)); return self
    def or_(self, exp): self.calls.append(("or", exp)); return self
    def order(self, k): self.sort_key=k; return self
    def in_(self, k, values): self.ids=(k,set(values)); return self
    def limit(self, n): self.end=n; return self
    def range(self, a, b): self.start,self.end=a,b+1; return self
    def execute(self):
        rows=self.db.tables[self.table]
        rows=[r for r in rows if all(r.get(k)==v for k,v in self.filters)]
        if self.ids: rows=[r for r in rows if r.get(self.ids[0]) in self.ids[1]]
        if self.sort_key: rows=sorted(rows,key=lambda r:r.get(self.sort_key,""))
        count=len(rows) if self.count else None
        rows=rows[self.start:self.end]
        if self.columns=="reference_id": rows=[{"reference_id":r["reference_id"]} for r in rows]
        return SimpleNamespace(data=rows,count=count)

class DB:
    def __init__(self, tables): self.tables=tables; self.queries=[]
    def table(self, name):
        q=Query(self,name);self.queries.append(q);return q

class ReviewedReferences(unittest.TestCase):
    def setUp(self):
        self.reference={"reference_id":"REF00001","citation_status":"RETRACTED_PUBLICATION",
            "citation_note":"Not supporting evidence","retracted_publication":True,
            "retraction_notice_url":"https://doi.org/10.1016/j.heliyon.2025.e44382"}
        self.evidence={"reference_id":"REF00001","entity_id":"PLANT_A","evidence_id":"E1","link_kind":"plant","retracted_publication":True}
        self.db=DB({publications.REFERENCE_VIEW:[self.reference],publications.EVIDENCE_VIEW:[self.evidence,
            {**self.evidence,"entity_id":"PLANT_B"},{**self.evidence,"retracted_publication":False}],
            "v_reference_review_summary":[{"total_publications":15703}],
            "plant_attribute_reference_link":[self.evidence],"genus_attribute_reference_link":[],
            "v_metabolite_family_reference_resolved":[]})
    def test_filter_and_numeric_year(self):
        with patch.object(publications,"get_db",return_value=self.db):
            self.assertEqual(publications.list_publications(query="a,b",journal="j",year_from=2020,year_to=2025,citation_status="RETRACTED_PUBLICATION",limit=50,offset=0),[self.reference])
        q=self.db.queries[0]
        self.assertIn(("gte","publication_year",2020),q.calls)
        self.assertIn(("lte","publication_year",2025),q.calls)
        self.assertEqual(len([x for x in q.calls if x[0]=="or"]),1)
        self.assertIn('journal.ilike."%j%"',q.calls[0][1])
        self.assertIn(("citation_status","RETRACTED_PUBLICATION"),q.filters)
    def test_two_phase_page_filters_and_order(self):
        self.db.tables[publications.REFERENCE_VIEW]=[
            {**self.reference,"reference_id":f"REF{i:05}"} for i in range(7,0,-1)]
        with patch.object(publications,"get_db",return_value=self.db):
            rows=publications.list_publications(limit=3,offset=2)
        self.assertEqual([r["reference_id"] for r in rows], ["REF00003","REF00004","REF00005"])
        self.assertEqual(self.db.queries[0].columns,"reference_id")
        self.assertEqual(self.db.queries[1].columns,"*")
        self.assertIsNone(self.db.queries[1].sort_key)
        self.assertEqual(self.db.queries[1].ids[1],{"REF00003","REF00004","REF00005"})

    def test_reversed_year(self):
        with self.assertRaises(HTTPException) as err: publications.list_publications(year_from=2025,year_to=2020)
        self.assertEqual(err.exception.status_code,422)
    def test_related_and_exact_warning(self):
        with patch.object(publications,"get_db",return_value=self.db):
            self.assertEqual(publications.get_retracted_evidence("plant","PLANT_A"),[self.evidence])
            self.assertEqual(publications.get_publication("REF00001"),self.reference)
            self.assertTrue(publications.get_publication_related_data("REF00001")["retracted_publication"])
            self.assertEqual(publications.get_publications_stats()["total_publications"],15703)
    def test_reference_search(self):
        with patch.object(search,"get_db",return_value=self.db):
            self.assertEqual(search.global_search("test","reference",10)["references"],[self.reference])
            self.assertEqual(search.autocomplete("test","reference",10)[0]["citation_status"],"RETRACTED_PUBLICATION")
