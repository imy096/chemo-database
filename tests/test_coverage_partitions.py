"""Regression checks for exact, bounded coverage-summary reads."""
from types import SimpleNamespace
import unittest
from fastapi import HTTPException
from backend.api.analytics import GAP_SUMMARY_GROUPS, safe_gap_summary_map

class DatabaseError(Exception):
    def __init__(self, code):
        self.code = code

class DB:
    def __init__(self, fail_key=None, fail_code="57014", fail_always=False, invalid=None):
        self.fail_key, self.fail_code, self.fail_always, self.invalid = fail_key, fail_code, fail_always, invalid
        self.calls = []
    def table(self, name):
        assert name == "v_gap_priority_summary"
        return Query(self)

class Query:
    def __init__(self, db):
        self.db=db
    def select(self, fields):
        assert fields == "gap_type,record_count"
        return self
    def in_(self, field, keys):
        assert field == "gap_type"
        self.keys=tuple(keys)
        return self
    def execute(self):
        db=self.db
        db.calls.append(self.keys)
        if db.fail_key in self.keys and (db.fail_always or db.calls.count(self.keys)==1):
            raise DatabaseError(db.fail_code)
        rows=[{"gap_type": key, "record_count": i} for i,key in enumerate(self.keys)]
        if db.invalid and self.keys == GAP_SUMMARY_GROUPS[0]:
            if db.invalid=="missing": rows.pop()
            elif db.invalid=="duplicate": rows.append(rows[0])
            elif db.invalid=="negative": rows[0]["record_count"]=-1
        return SimpleNamespace(data=rows)

class CoveragePartitions(unittest.TestCase):
    def test_exact_complete_summary(self):
        db=DB()
        result=safe_gap_summary_map(db)
        self.assertEqual(db.calls,list(GAP_SUMMARY_GROUPS))
        self.assertEqual(set(result),{k for group in GAP_SUMMARY_GROUPS for k in group})
        self.assertEqual(len(result),9)

    def test_cancelled_read_retries_once(self):
        keys=GAP_SUMMARY_GROUPS[-1]
        db=DB(fail_key=keys[0])
        self.assertEqual(len(safe_gap_summary_map(db)),9)
        self.assertEqual(db.calls.count(keys),2)

    def test_second_timeout_fails_instead_of_inventing_counts(self):
        keys=GAP_SUMMARY_GROUPS[-1]
        db=DB(fail_key=keys[0],fail_always=True)
        with self.assertRaises(HTTPException) as err:
            safe_gap_summary_map(db)
        self.assertEqual(err.exception.status_code,503)
        self.assertEqual(db.calls.count(keys),2)

    def test_denied_request_is_not_retried(self):
        keys=GAP_SUMMARY_GROUPS[0]
        db=DB(fail_key=keys[0],fail_code="42501")
        with self.assertRaises(HTTPException) as err:
            safe_gap_summary_map(db)
        self.assertEqual(err.exception.status_code,503)
        self.assertEqual(db.calls.count(keys),1)

    def test_missing_duplicate_negative_counts_fail(self):
        for invalid in ("missing","duplicate","negative"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(HTTPException) as err:
                    safe_gap_summary_map(DB(invalid=invalid))
                self.assertEqual(err.exception.status_code,503)
