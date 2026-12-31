"""Ballot previews use the locked grant and deduct both paid and reserved CKB."""
from pathlib import Path
import shutil
import subprocess
import unittest


NODE = shutil.which("node") or shutil.which("node.cmd")
SCRIPT = Path(__file__).resolve().parents[1] / "spark_web/static/partial_settlement.js"


@unittest.skipUnless(NODE, "Node.js is required for the UI check")
class OpinionBudget(unittest.TestCase):
    def check_script(self, script):
        prelude = """
            const assert = require('node:assert/strict');
            require(process.argv[1]);
            const {proposalHint, paymentHint, normalizeAmount, formatAmount, quote} = globalThis.PartialSettlement;
            const funds = {grant_usd:'1000', grant_ckb:'10000', paid_ckb:'3500', reserved_ckb:'2500'};
        """
        subprocess.run([NODE, "-e", prelude + script, str(SCRIPT)], check=True, timeout=10)

    def test_percentage_is_of_original_grant_and_increment_can_use_balance(self):
        self.check_script("""
            assert.deepEqual(proposalHint(funds, ''), {text:'可用余额 4,000 CKB'});
            for (const raw of ['40%', ' 40.00 ％ ', '$400', 'USD 400', '400.00 USD', '400']) {
                assert.deepEqual(proposalHint(funds, raw), {text:'本次建议 4,000 CKB · 可用余额 4,000 CKB'});
            }
            assert.ok(quote(funds, 'add', '40%').error);
            for (const raw of ['400.01', '40.01%']) {
                assert.match(proposalHint(funds, raw).error, /超过可用余额/);
            }
        """)

    def test_exact_shannons_and_rounding_down(self):
        self.check_script("""
            const terms = {...funds, grant_usd:'680', grant_ckb:'580700'};
            assert.match(proposalHint(terms, '192').text, /163,962[.]35294117 CKB/);
            const tiny = {...funds, grant_ckb:'100000000.00000001', paid_ckb:'100000000', reserved_ckb:'0'};
            assert.equal(proposalHint(tiny, '').text, '可用余额 0.00000001 CKB');
            const last = {...funds, grant_ckb:'0.00000003', paid_ckb:'0.00000002', reserved_ckb:'0'};
            assert.ok(proposalHint(last, '33%').error);
            assert.equal(proposalHint(last, '34%').error, undefined);
            assert.ok(proposalHint(last, '67%').error);
        """)

    def test_only_partial_settlements_must_leave_a_remainder(self):
        self.check_script("""
            for (const choice of ['关停并部分拨款', '部分通过并结项']) {
                for (const raw of ['40%', '400 USD']) {
                    assert.match(proposalHint(funds, raw, choice).error, /正式决议不接受/);
                    assert.equal(proposalHint(funds, raw, '通过评审').error, undefined);
                }
                assert.equal(proposalHint(funds, '39.99%', choice).error, undefined);
                assert.match(proposalHint(funds, '40.01%', choice).error, /超过可用余额/);
            }
        """)

    def test_payment_reference_warns_without_rejecting_a_suggestion(self):
        self.check_script("""
            const terms={...funds, grant_ckb:'10,000', paid_ckb:'3，500'};
            assert.deepEqual(paymentHint(terms), {balance:'4,000 CKB', warning:''});
            for (const [unit,exact,over] of [['CKB','4,000','4，000.00000001'],['USD','400.00','400.01']]) {
                assert.equal(paymentHint(terms, exact, unit).warning, '');
                const result=paymentHint(terms, over, unit);
                assert.equal(result.error, undefined);
                assert.match(result.warning, /超过可用余额/);
            }
            const tiny={...funds, grant_ckb:'0.00000003', paid_ckb:'0.00000002', reserved_ckb:'0'};
            assert.deepEqual(paymentHint(tiny, '666.66', 'USD'), {balance:'0.00000001 CKB', warning:''});
            assert.match(paymentHint(tiny, '666.67', 'USD').warning, /超过可用余额/);
        """)

    def test_payment_reference_distinguishes_unknown_and_zero(self):
        self.check_script("""
            const unknown={balance:'待核',warning:''};
            assert.deepEqual(paymentHint(null), unknown);
            for (const key of ['grant_ckb', 'paid_ckb', 'reserved_ckb']) {
                assert.deepEqual(paymentHint({...funds, [key]:''}, '9999', 'CKB'), unknown);
            }
            assert.deepEqual(paymentHint({...funds, reserved_ckb:'6501'}), unknown);
            const full=paymentHint({...funds, reserved_ckb:'6500'}, '0.01', 'CKB');
            assert.equal(full.balance, '0 CKB');
            assert.match(full.warning, /超过可用余额/);
            const noRate={...funds, grant_usd:''};
            assert.deepEqual(paymentHint(noRate,'1000','USD'), {balance:'4,000 CKB', warning:''});
            assert.match(paymentHint(noRate, '4001', 'CKB').warning, /超过可用余额/);
        """)

    def test_payment_amounts_use_exact_decimal_strings_and_valid_grouping(self):
        self.check_script("""
            const large='999,999,999,999,999,999,999,999.00000001';
            assert.equal(formatAmount(large, 'CKB'), large+' CKB');
            assert.match(paymentHint(funds, large, 'CKB').warning, /超过可用余额/);
            assert.equal(normalizeAmount('1，000.10', 'USD'), '1000.1');
            assert.equal(formatAmount('1000.10', 'USD'), '1,000.1 USD');
            assert.equal(formatAmount('0.00000000', 'CKB'), '0 CKB');
            for (const raw of [null, '', '1,00', '010', '1.000000001', '1e9', '-1', '1'.repeat(25)]) {
                assert.equal(normalizeAmount(raw, 'CKB'), null);
                assert.equal(formatAmount(raw, 'CKB'), '待核');
            }
            assert.equal(normalizeAmount('0.001', 'USD'), null);
            assert.equal(normalizeAmount('123', ''), null);
        """)

    def test_unknown_amounts_do_not_imply_zero_or_block_an_opinion(self):
        self.check_script("""
            for (const key of Object.keys(funds)) {
                const result = proposalHint({...funds, [key]:''}, '50%');
                assert.match(result.text, /待核/);
                assert.equal(result.error, undefined);
            }
            assert.match(proposalHint(null, '50%').text, /待核/);
            assert.ok(proposalHint({...funds, reserved_ckb:'6500'}, '1%').error);
            assert.ok(proposalHint({...funds, reserved_ckb:'6501'}, '1%').error);
            for (const raw of ['0', '-1', '$10%', '1.001', '100.01%']) {
                assert.ok(proposalHint(funds, raw).error);
            }
        """)
