"""Offline contract checks: no live Supabase writes or credentials."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from backend.api import plants, search, analytics, therapeutics, graph

VIEW = "v_organism_taxonomy_review"
REVIEWED = {"plant_id":"P1","plant_name_raw":"Source synonym","accepted_scientific_name":"Accepted name",
            "taxonomy_status":"REVIEWED_PLANT","genus":"Accepted","tax_id":"123"}
UNRESOLVED = {"plant_id":"P2","plant_name_raw":"Unresolved source","accepted_scientific_name":None,
              "taxonomy_status":"UNRESOLVED","genus":None,"tax_id":None}
NONPLANT = {"plant_id":"P3","plant_name_raw":"Fungus","taxonomy_status":"REVIEWED_NONPLANT",
            "accepted_scientific_name":"Fungus name","genus":"Fungus"}
class Query:
    def __init__(self, db, table):
        self.db, self.table = db, table
        self.rows = list(db.tables[table]); self.count = False; self.head = False
    def select(self, columns="*", count=None, head=False):
        self.count = count == "exact"; self.head = head; return self
    def eq(self, key, value):
        self.rows=[r for r in self.rows if r.get(key)==value];return self
    def in_(self,key,values):
        self.rows=[r for r in self.rows if r.get(key) in values];return self
    def order(self,*args,**kwargs): return self
    def or_(self,expr):
        import re
        self.db.expression=expr
        filters=re.findall(r'(\w+)\.ilike\."%([^"]*)%"',expr)
        self.rows=[r for r in self.rows if any(value.casefold() in str(r.get(key) or "").casefold() for key,value in filters)]
        return self
    def range(self,start,end): self.total=len(self.rows);self.rows=self.rows[start:end+1];return self
    def limit(self,n): self.rows=self.rows[:n];return self
    def execute(self):
        return SimpleNamespace(data=[] if self.head else [dict(r) for r in self.rows],
                               count=getattr(self,"total",len(self.rows)) if self.count else None)
class DB:
    def __init__(self):
        self.tables={VIEW:[REVIEWED,UNRESOLVED,NONPLANT],
                     "v_plant_compound":[{"plant_id":"P2","compound_id":"C1"}],
                     "plant_attribute_evidence":[],"v_plant_genus_context":[{"plant_id":"P1","attribute_type":"ethnobotany"}],
                     "v_therapeutic_plants":[{"plant_id":"P2","genus":"incorrect","scientific_name":"incorrect","concept_normalized":"test"}],
                     "v_therapeutic_evidence":[{"plant_id":"P2","family":"incorrect","evidence_group":"ethnobotany"}]}
        self.calls=[];self.expression=""
    def table(self,name):
        self.calls.append(name);return Query(self,name)

class TestTaxonomyRelease(unittest.TestCase):
    def setUp(self): self.db=DB()
    def test_list_uses_reviewed_view_and_preserves_all_sources(self):
        with patch.object(plants,"get_db",return_value=self.db):
            all_rows=asyncio.run(plants.get_plants(skip=0,limit=50))
            reviewed=asyncio.run(plants.get_plants(skip=0,limit=50,taxonomy_status="REVIEWED_PLANT",q="Accepted"))
        self.assertEqual(all_rows["total_count"],3)
        self.assertEqual([r["plant_id"] for r in reviewed["data"]],["P1"])
        self.assertIn("accepted_scientific_name.ilike.",self.db.expression)
        self.assertNotIn("plant_taxon",self.db.calls)
    def test_unresolved_detail_retains_compound_links_without_accepted_taxonomy(self):
        with patch.object(plants,"get_db",return_value=self.db):
            row=asyncio.run(plants.get_plant_detail("P2"))
        self.assertIsNone(row["genus"])
        self.assertIsNone(row["accepted_scientific_name"])
        self.assertEqual(row["compound_count"],1)
    def test_genus_evidence_only_for_reviewed_plants(self):
        with patch.object(plants,"get_db",return_value=self.db):
            for plant_id in ("P2","P3"):
                self.assertEqual(asyncio.run(plants.get_plant_genus_context(plant_id))["data"],[])
            self.assertNotIn("v_plant_genus_context",self.db.calls)
            self.assertEqual(asyncio.run(plants.get_plant_genus_context("P1"))["count"],1)
    def test_search_uses_reviewed_data(self):
        with patch.object(search,"get_db",return_value=self.db):
            result=search.global_search("name","plants",20)
        self.assertEqual(self.db.calls,[VIEW])
        self.assertIn("accepted_scientific_name.ilike.",self.db.expression)
        self.assertEqual(len(result["plants"]),2)
    def test_coverage_counts_distinguish_reviewed_nonplants(self):
        result=analytics.taxonomy_review_counts(self.db)
        self.assertEqual(result,{"organism_source_records":3,"reviewed_plant_records":1,"reviewed_nonplant_records":1,"taxonomy_unresolved_records":1})
    def test_therapeutic_evidence_masks_legacy_taxonomy(self):
        with patch.object(therapeutics,"get_db",return_value=self.db):
            result=asyncio.run(therapeutics.get_plant_therapeutics("P2"))
        self.assertIsNone(result["concept_rows"][0]["genus"])
        self.assertIsNone(result["concept_rows"][0]["scientific_name"])
        self.assertIsNone(result["evidence"][0]["family"])
        self.assertEqual(result["evidence"][0]["taxonomy_status"],"UNRESOLVED")
    def test_focused_graph_resolves_hyphenated_catalogue_name_to_source_id(self):
        self.db.tables[VIEW]=[{"plant_id":"PLANT_A","plant_name_raw":"Artemisia herba-alba",
                               "accepted_scientific_name":"Artemisia herba-alba","taxonomy_status":"REVIEWED_PLANT"}]
        self.db.tables["compound"]=[]
        self.db.tables["plant_compound"]=[
            {"plant_compound_id":"L1","plant_id":"PLANT_A","plant_name_raw":"Artemisia herba alba","compound_id":"C1","compound_name_raw":"one"},
            {"plant_compound_id":"L2","plant_id":"PLANT_B","plant_name_raw":"Artemisia herba alba","compound_id":"C2","compound_name_raw":"two"},
        ]
        with patch.object(graph,"get_db",return_value=self.db):
            result=asyncio.run(graph.get_focused_graph(q="Artemisia herba-alba",graph_mode="plant_compound",pool_limit=100,min_score=0))
        self.assertEqual(result["meta"]["match_strategy"],"catalogue_id")
        self.assertEqual(result["meta"]["resolved_plant_ids"],["PLANT_A"])
        self.assertEqual(result["meta"]["candidate_rows"],1)
        self.assertEqual(result["meta"]["edge_count"],1)
        self.assertEqual(result["edges"][0]["source"],"PLANT_A")
        self.assertEqual(result["meta"]["matched_plant_labels"],["Artemisia herba alba"])
    def test_graph_retains_unresolved_source_record_link(self):
        self.db.tables["compound"]=[]
        self.db.tables["plant_compound"]=[{"plant_compound_id":"L1","plant_id":"P2","plant_name_raw":"old source spelling","compound_id":"C1","compound_name_raw":"one"}]
        with patch.object(graph,"get_db",return_value=self.db):
            result=asyncio.run(graph.get_focused_graph(q="Unresolved source",graph_mode="plant_compound",pool_limit=100,min_score=0))
        self.assertEqual(result["meta"]["edge_count"],1)
        self.assertEqual(result["edges"][0]["source"],"P2")
    def test_therapeutic_concept_reports_truncation_without_implying_missing_evidence(self):
        self.db.tables["v_therapeutic_concepts"]=[{"concept_normalized":"test","plant_count":2,"total_evidence_records":2}]
        self.db.tables["v_therapeutic_plants"]=[
            {"plant_id":"P1","concept_normalized":"test"},{"plant_id":"P2","concept_normalized":"test"}]
        self.db.tables["v_therapeutic_evidence"]=[
            {"evidence_id":"E1","plant_id":"P1","concept_normalized":"test","evidence_group":"ethnobotany"},
            {"evidence_id":"E2","plant_id":"P2","concept_normalized":"test","evidence_group":"medicinal_potential"}]
        with patch.object(therapeutics,"get_db",return_value=self.db):
            partial=asyncio.run(therapeutics.get_therapeutic_concept_detail("test",plant_limit=1,evidence_limit=1))
            full=asyncio.run(therapeutics.get_therapeutic_concept_detail("test",plant_limit=500,evidence_limit=500))
        self.assertEqual(partial["coverage"],{"plant_rows_returned":1,"plant_rows_total":2,"evidence_rows_returned":1,"evidence_rows_total":2,"truncated":True})
        self.assertEqual(full["coverage"],{"plant_rows_returned":2,"plant_rows_total":2,"evidence_rows_returned":2,"evidence_rows_total":2,"truncated":False})
if __name__ == "__main__": unittest.main()
