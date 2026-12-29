"""Read-only CLI and cross-batch evidence immutability."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_fund_dispositions as f
import test_fund_delta as d
import test_execution_receipts as receipts
from tools import check_fund_increment as cli


class Increment(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.old,self.new=root/"before",root/"after"
        self.base=f.sample()
        for folder in self.old,self.new:
            folder.mkdir()
            self.write(folder,"capture",self.base.capture)
            self.write(folder,"registry",self.base.registry)

    def write(self, folder, name, value):
        (folder/(name+".json")).write_text(json.dumps(value),encoding="utf8")

    def compare(self):
        with patch("urllib.request.urlopen",side_effect=AssertionError("network")), \
                patch("sqlite3.connect", side_effect=AssertionError("database")):
            return cli.compare(cli.read_batch(self.old),cli.read_batch(self.new))

    def call(self, code):
        out=io.StringIO()
        with patch("sys.argv",["command",str(self.old),str(self.new)]),redirect_stdout(out),redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(),code)
        self.assertEqual(bool(out.getvalue()),code!=2)
        return json.loads(out.getvalue()) if code!=2 else None

    def test_idempotent(self):
        self.assertEqual(self.call(0)["state"],"unchanged")
        self.assertFalse(self.compare()["posting_allowed"])
        self.assertFalse(self.compare()["review_decisions_transferred"])

    def test_changed_registry_evidence_is_blocked(self):
        self.base.registry["projects"][0]["reviewer"]="changed"
        self.write(self.new,"registry",self.base.registry)
        self.call(2)

    def test_new_dispositions_and_omission(self):
        self.write(self.new,"dispositions",f.data(f.record()))
        result=self.call(1)
        self.assertEqual(result["state"],"evidence_only")
        self.assertEqual(result["changed_projects"],{"1":["historical_facts"]})
        self.assertFalse(result["alerts"]["appeared"])
        self.old,self.new=self.new,self.old
        self.call(2)

    def test_identical_alert_despite_changed_batch_id(self):
        self.base.capture["references"][0]["amount"]="100"
        self.write(self.old,"capture",self.base.capture)
        d.refund(self.base.capture)
        self.write(self.new,"capture",self.base.capture)
        result=self.compare()
        self.assertEqual(result["state"],"advanced")
        self.assertEqual(result["alerts"]["remaining"],1)
        self.assertFalse(result["alerts"]["appeared"])

    def test_receipt_verification_is_explicit_and_cumulative(self):
        obj=receipts.ExecutionReceipts()
        obj.setUp()
        doc=dict(schema="spark.execution-receipts.v1",items=[obj.row])
        self.write(self.new,"receipts",doc)
        result=self.call(1)
        self.assertEqual(result["state"],"evidence_only")
        self.assertFalse(result["execution_outputs"][0]["payment_authorized"])
        self.assertEqual(result["current_batch"]["receipt_count"],1)
        self.assertEqual(len(result["current_batch"]["receipts_digest"]),64)
        self.write(self.old,"receipts",doc)
        self.call(0)
        self.write(self.new,"receipts",dict(doc,items=[]))
        self.call(2)
        self.write(self.new,"receipts",dict(doc,items=[obj.row]*2))
        self.call(2)

    def test_invalid_optional_sources_fail_closed(self):
        for name in ("receipts","dispositions"):
            p=self.new/(name+".json")
            for raw in ["null","{}",'{"schema":1,"schema":1}',"[]"]:
                p.write_text(raw)
                self.call(2)
            p.unlink()
            p.symlink_to(self.new/"missing")
            self.call(2)
            p.unlink()
