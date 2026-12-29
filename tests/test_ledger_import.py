from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from spark_web import decision_store, ledger_import as ingest, fund_ledger as ledger, legacy, storage
from tools.check_upgrade import FILES
from test_ledger_proof import PROJECT, address

TX="0x"+"a"*64


def demo():
    rows, tables = [], []
    for kind in sorted(ingest.KINDS):
        parents = list(ingest.PAGES) if kind in ("adjustments","fund_usage") else ["dashboard"]
        for parent in parents:
            table = kind + "-" + parent
            tables.append(dict(kind=kind, parent_id=parent, source_id=table, count=1))
            f = {"title":"test"}
            if kind in ingest.PAGES:
                f.update(topic_id="900" if kind=="ongoing_projects" else "", wallet=address(PROJECT))
            if kind in ("transactions","fund_usage"):
                f.update(title=f"[<b>{TX}</b>](https://example.invalid/{TX})",amount="2,345.00000001 CKB")
            if kind=="adjustments":
                f={}
            rows.append(dict(kind=kind, row_id=kind if kind in ingest.PAGES else table, fields=f,
                             source_id=table,parent_id=parent))
    return rows,tables


class Migration(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path=self.root/FILES[0]
        self.enterContext(patch.object(legacy,"DATA_PATH",self.path))
        self.enterContext(patch.object(storage,"DATA_PATH",self.path))
        self.store=storage.Store(self.root/"spark_workbench.db")
        legacy._atomic_json(self.path,{"meetings":[]})
        self.projects={"projects":[{"topic_id":"900","current_status":"In-Progress"}]}
        self.rows,self.tables=demo()

    def ingest(self):
        decision_store.initialize(self.store)
        with self.store.transaction() as db:
            rows=ingest.build(db,self.projects,self.rows,self.tables)
            ledger.stage(db,rows,"test")
            ledger.validate(db)
            return ledger.facts(db)

    def test_no_misparsing_or_cross_currency_total(self):
        self.assertEqual(ingest.money("1,234.01 CKB + 600 USDI"),{"CKB":"1234.01","USDI":"600"})
        for value in ("15%","500","1,2 CKB","1,000 CKB (20%)","1.000000001 CKB","50 CKB + 35 CKB",""):
            self.assertFalse(ingest.money(value))
        self.assertFalse(ingest._hash(TX+" 0x"+"1"*64))

    def test_no_guessing_and_no_double_import(self):
        a=self.ingest()
        self.assertEqual(self.ingest(),a)
        self.assertEqual(len(self.store.audit_events()),1)
        summary=ingest.reconcile(a)
        self.assertEqual(summary["flags"]["shared_wallet"],2)
        self.assertEqual(summary["flags"]["missing_topic"],1)
        self.assertEqual(summary["flags"]["blank"],2)
        self.assertEqual(summary["comparisons"]["cross_table_hashes"],1)
        self.assertEqual(summary["comparisons"]["repeated_usage_hashes"],1)
        self.assertEqual(summary["automatic_payments"],0)
        self.rows[0]["fields"]["title"]="change"
        with self.assertRaises(ledger.LedgerError):
            self.ingest()
        self.assertEqual(len(self.store.audit_events()),1)

    def test_incomplete_or_duplicate_sources_fail(self):
        self.tables.pop()
        with self.assertRaises(ledger.LedgerError):
            self.ingest()
        self.rows,self.tables=demo()
        self.rows[-1]["row_id"]=self.rows[0]["row_id"]
        with self.assertRaises(ledger.LedgerError):
            self.ingest()
        self.assertFalse(self.store.audit_events())

    def test_interrupted_sql_leaves_no_new_tables(self):
        with self.store.transaction() as db:
            db.execute("""CREATE TRIGGER fail_import BEFORE INSERT ON audit_events
                          BEGIN SELECT RAISE(ABORT,'error'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.ingest()
        self.assertFalse(self.store.query("select name from sqlite_master where name like 'fund_%'"))

    def test_bad_topic_link_does_not_inherit_identity(self):
        fields=dict(topic_id="900",proposal_url="https://talk.nervos.org/t/901")
        self.assertEqual(ingest._resolve(fields,{"900","901"}),("",["topic_conflict"]))

    def test_full_isolated_rehearsal(self):
        for name in FILES[1:]:
            (self.root/name).write_text(json.dumps(self.projects))
        for name,rows in (("tables",self.tables),("rows",self.rows)):
            (self.root/(name+".json")).write_text(json.dumps(rows))
        self.store.audit("test","old","test",{})
        self.store.set_meta("legacy_imported_v1","existing")
        with sqlite3.connect(self.store.path) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        before=self.store.path.read_bytes()
        script=Path(__file__).resolve().parents[1]/"tools"/"rehearse_funds.py"
        p=subprocess.run([sys.executable,"-I","-B",str(script),str(self.root),str(self.root)],capture_output=True)
        self.assertEqual(p.returncode,0,p.stderr.decode())
        self.assertEqual(json.loads(p.stdout)["restores"],2)
        self.assertEqual(before,self.store.path.read_bytes())

    def test_local_wallet_only_and_no_external_rows(self):
        decision_store.initialize(self.store)
        with self.store.read_snapshot() as conn:
            wallet = dict(topic_id="900",wallet=address(PROJECT),source="approved mapping",reviewer="reviewer",
                          source_digest="1"*64)
            rows=ingest.build(conn,self.projects,wallets=[wallet])
            self.assertFalse(any(r["ref"].startswith("notion/") for r in rows))
            self.assertIn("wallet/900",{r["ref"] for r in rows})
            with self.assertRaises(ledger.LedgerError):
                ingest.build(conn,self.projects,wallets=[wallet,wallet])
            with self.assertRaises(ledger.LedgerError):
                ingest.build(conn,self.projects,wallets=[dict(wallet,source_digest="")])
            combined=ingest.build(conn,self.projects,self.rows,self.tables,wallets=[wallet])
            page=next(x for x in combined if x["ref"]=="wallet/900")
            self.assertEqual(page["body"]["issues"],["wallet_conflict"])
