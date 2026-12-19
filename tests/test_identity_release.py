"""Offline regression tests for the ACPP identity-supported API transition.
Run in the configured project environment: python -m unittest discover -s tests -p test_identity_release.py -v
No network or production credentials are used.
"""
import asyncio
import hashlib
import re
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from backend.api import targets, graph, compounds


class MockAPIError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class Query:
    def __init__(self, db, table):
        self.db, self.table = db, table
        self.filters = []
        self.expression = None
        self.start = 0
        self.stop = None
        self.with_count = False
        self.head = False
        self.orders = []
    def select(self, columns="*", count=None, head=False):
        self.with_count = count == "exact"
        self.head = head
        return self
    def eq(self, col, value):
        self.filters.append(lambda row: row.get(col) == value)
        return self
    def gte(self, col, value):
        self.filters.append(lambda row: row.get(col) is not None and row[col] >= value)
        return self
    def or_(self, expression):
        self.expression = expression
        return self
    def order(self, col, desc=False):
        self.orders.append((col, desc))
        return self
    def range(self, start, end):
        self.start, self.stop = start, end + 1
        return self
    def limit(self, n):
        self.stop = self.start + n
        return self
    def execute(self):
        self.db.calls.append(self.table)
        if self.table in self.db.errors:
            raise self.db.errors[self.table]
        if self.table not in self.db.tables:
            raise MockAPIError("PGRST205", f"Could not find public.{self.table} in schema cache")
        rows = [dict(row) for row in self.db.tables[self.table]]
        for test in self.filters:
            rows = [row for row in rows if test(row)]
        if self.expression:
            values = re.findall(r'(\w+)\.ilike\."%([^"]*)%"', self.expression)
            rows = [row for row in rows if any(value.casefold() in str(row.get(col) or "").casefold()
                                              for col, value in values)]
        for col, desc in reversed(self.orders):
            rows.sort(key=lambda row: (row.get(col) is None, row.get(col) or ""), reverse=desc)
        count = len(rows) if self.with_count else None
        end = min(self.stop if self.stop is not None else len(rows), self.start + self.db.cap)
        return SimpleNamespace(data=[] if self.head else rows[self.start:end], count=count)


class DB:
    def __init__(self,tables,cap=1000,errors=None):
        self.tables = tables
        self.cap = cap
        self.errors = errors or {}
        self.calls = []
    def table(self, name):
        return Query(self, name)


def interaction(id, gene, external, compound="C1", score=600):
    return {"interaction_id": id, "compound_id": compound, "compound_name_raw": compound,
            "gene_name": gene, "target_external_id": external, "target_species": "human",
            "score": score, "action": "binding", "mode": "activation"}


class IdentityReleaseTests(unittest.TestCase):
    def test_target_detail_uses_reviewed_view_and_exact_summary_key(self):
        db = DB({"v_target_summary":[{"target_key":"GENE","gene_name":"GENE","target_external_id":"P1"}],
                 "v_compound_target":[interaction("1"," GENE ","P1"), interaction("2","GENE","P2"),
                                      interaction("3","OTHER","GENE"),interaction("4","GENELONG","P4")],
                 "lincs_signature_long":[],
                 "compound_target_interaction":[interaction("leak","GENE","RAWP")]},cap=1)
        with patch.object(targets,"get_db",return_value=db):
            result = asyncio.run(targets.get_target_detail("GENE"))
        self.assertEqual({r["interaction_id"] for r in result["compound_links"]},{"1","2"})
        self.assertNotIn("compound_target_interaction",db.calls)
        self.assertIn("association_note",result)

    def test_external_key_only_matches_blank_gene(self):
        db = DB({"v_target_summary":[{"target_key":"P1","gene_name":None,"target_external_id":"P1"}],
                 "v_compound_target":[interaction("1"," ","P1"),interaction("2",None," P1 "),
                                      interaction("3","NAMED","P1")],"lincs_signature_long":[]})
        with patch.object(targets,"get_db",return_value=db):
            result = asyncio.run(targets.get_target_detail("P1"))
        self.assertEqual({r["interaction_id"] for r in result["compound_links"]},{"1","2"})

    def test_distinct_source_interactions_have_distinct_audited_edge_ids(self):
        rows = [interaction("I1","GENE","P1"),interaction("I2","GENE","P1"),interaction("I1","GENE","P1")]
        result = graph.build_compound_target_graph(rows)
        self.assertEqual(result["meta"]["edge_count"],2)
        self.assertEqual({r["edge_id"] for r in result["edges"]},
                         {hashlib.md5(f"ACPP:compound-target:{i}".encode()).hexdigest() for i in ("I1","I2")})
        self.assertEqual(result["meta"]["target_count"],1)

    def test_auto_scope_prefers_focused_after_release(self):
        db = DB({"v_network_target_interactions_focused":[interaction("1","GENE","P1")],
                 "v_compound_target":[interaction("2","OTHER","P2")]})
        with patch.object(graph,"get_db",return_value=db):
            result=asyncio.run(graph.get_knowledge_graph("compound_target",150,400,"auto"))
        self.assertEqual(result["meta"]["network_scope"],"focused")
        self.assertEqual(result["edges"][0]["interaction_id"],"1")
        self.assertNotIn("v_compound_target",db.calls)

    def test_auto_scope_labels_legacy_fallback(self):
        db=DB({"v_compound_target":[interaction("2","GENE","P2")]})
        with patch.object(graph,"get_db",return_value=db):
            result=asyncio.run(graph.get_knowledge_graph("compound_target",150,400,"auto"))
        self.assertEqual(result["meta"]["network_scope"],"complete")
        self.assertTrue(result["meta"]["scope_warning"])
        self.assertEqual(db.calls,["v_network_target_interactions_focused","v_compound_target"])

    def test_focused_explicit_scope_never_falls_back(self):
        db=DB({"v_compound_target":[interaction("2","GENE","P2")]})
        with patch.object(graph,"get_db",return_value=db), self.assertRaises(HTTPException) as err:
            asyncio.run(graph.get_knowledge_graph("compound_target",150,400,"focused"))
        self.assertEqual(err.exception.status_code,503)
        self.assertNotIn("v_compound_target",db.calls)

    def test_permission_error_never_falls_back(self):
        db=DB({"v_compound_target":[interaction("2","GENE","P2")]},
              errors={"v_network_target_interactions_focused":MockAPIError("42501","permission denied")})
        with patch.object(graph,"get_db",return_value=db), self.assertRaises(HTTPException):
            asyncio.run(graph.get_knowledge_graph("compound_target",150,400,"auto"))
        self.assertNotIn("v_compound_target",db.calls)

    def test_focus_search_uses_scoped_view_and_pagination(self):
        db=DB({"v_network_target_interactions_focused":[interaction("1","GENE","P1"),interaction("2","GENE","P2"),
                  interaction("3","OTHER","P3")],"v_compound_target":[interaction("4","GENE","P4")]},cap=1)
        with patch.object(graph,"get_db",return_value=db):
            result=asyncio.run(graph.get_focused_graph("GENE","compound_target",100,0,"focused"))
        self.assertEqual(result["meta"]["network_scope"],"focused")
        self.assertEqual(result["meta"]["matched_rows"],2)
        self.assertEqual({r["interaction_id"] for r in result["edges"]},{"1","2"})

    def test_chembl_source_count_and_identity_status(self):
        marker="identity_supported_source_experiment_not_independently_validated"
        db=DB({"v_compound_chembl":[{"compound_id":"C1","record_fingerprint":"fp1","validation_status":marker}],
               "compound_chembl_activity":[{"compound_id":"C1"} for _ in range(3)]})
        with patch.object(compounds,"get_db",return_value=db):
            result=asyncio.run(compounds.get_chembl("C1"))
        self.assertEqual(result["quality_summary"]["source_rows"],3)
        self.assertEqual(result["quality_summary"]["withheld_rows"],2)
        self.assertEqual(result["quality_summary"]["evidence_status"],marker)

    def test_unresolved_pubchem_support_withholds_structure(self):
        db=DB({"v_compound_annotation_status":[{"compound_id":"C1","identity_hold":False,
               "pubchem_candidate_count":1,"pubchem_identity_supported_single":False}],
               "compound_structure_files":[{"compound_id":"C1","file_path":"disputed.sdf"}]})
        with patch.object(compounds,"get_db",return_value=db):
            result=asyncio.run(compounds.get_structure_files("C1"))
        self.assertEqual(result["status"],"withheld_identity_review")
        self.assertNotIn("compound_structure_files",db.calls)

    def test_legacy_annotation_contract_remains_compatible(self):
        db=DB({"v_compound_annotation_status":[{"compound_id":"C1","identity_hold":False,"pubchem_candidate_count":1}],
               "compound_structure_files":[{"compound_id":"C1","file_path":"old.sdf"}]})
        with patch.object(compounds,"get_db",return_value=db):
            result=asyncio.run(compounds.get_structure_files("C1"))
        self.assertEqual(len(result["data"]),1)


if __name__ == "__main__":
    unittest.main()
