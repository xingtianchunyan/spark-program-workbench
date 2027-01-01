"""Only fresh, verified proofs may change a project's displayed funding."""
import json
import unittest
from unittest.mock import patch

from spark_web import (chain, funding_evidence, receipt_retry, tracking_chain, tracking_funding as funding,
                       tracking_payouts as payouts, tracking_review)


TOPIC = "900001"
ADDRESS = chain.encode_address(chain.SHORT_CODE_HASHES[0][0], "type", "0x" + "22" * 20)
OTHER = chain.encode_address(chain.SHORT_CODE_HASHES[0][0], "type", "0x" + "33" * 20)
TX = ["0x" + digit * 64 for digit in "abcdef"]
PROOF = dict(amount="15.25", block=123, outputs=[1])


def posts(stage, count=5, recipient=ADDRESS):
    def post(number, text, author="xingtianchunyan"):
        return dict(post_number=number, username=author, cooked=f"<p>{text}</p>")

    items = [post(1, recipient, "creator")]
    if stage == "In-Progress":
        items.append(post(2, "The committee has approved the project for 500 USD (200,000 CKB)."))
        for i, text in enumerate("一二三四五六"[:count]):
            items.append(post(i + 3, f"第{text}笔资助 10% 已发放，交易哈希：" + TX[i]))
    else:
        title = "项目结项报告" if stage == "Completion" else "终止资助公告"
        items.append(post(9, title + "</p><p>资金发放明细</p><p>首款 " + " ".join(TX[:count])))
    return items


def refresh(stage, fresh, prior=None, succeed=()):
    def verify(rpc, tx, address, sender=""):
        if tx in succeed:
            return dict(PROOF)
        raise chain.ChainError("offline")

    before = json.dumps(prior)
    with patch.object(tracking_chain, "verify", side_effect=verify) as call:
        if stage == "In-Progress":
            data = funding.capture(fresh, "creator", TOPIC, prior, rpc="mock")
        else:
            data = payouts.capture(fresh, TOPIC, stage, prior=prior, rpc="mock")
    assert json.dumps(prior) == before
    assert len(call.call_args_list) <= 4
    return json.loads(json.dumps(data)), [c.args[1:] for c in call.call_args_list]


def row(stage, data):
    field = "funding_notices" if stage == "In-Progress" else "payout_report"
    return dict(topic_id=TOPIC, current_status=stage, **{field: data})


class ReceiptRetry(unittest.TestCase):
    def test_four_failures_cannot_hide_the_fifth_receipt(self):
        for stage in ("In-Progress", "Completion", "Closure"):
            with self.subTest(stage=stage):
                fresh = posts(stage)
                one, first = refresh(stage, fresh, succeed=[TX[4]])
                self.assertEqual([c[0] for c in first], TX[:4])
                two, next_calls = refresh(stage, fresh, one, [TX[4]])
                self.assertEqual([c[0] for c in next_calls], [TX[4], *TX[:3]])
                self.assertNotIn(ADDRESS, str(two))
                project = row(stage, two)
                view = funding.presentation(project, stage)
                self.assertEqual(view["verified_count"], 1)
                self.assertTrue(view["paid"]["conflict"])
                if stage == "In-Progress":
                    self.assertEqual(view["approved"]["value"], "500")
                    self.assertEqual(view["paid"]["value"], "15.25")
                    self.assertEqual(set(funding_evidence.verified(TOPIC, project)), {TX[4]})
                else:
                    self.assertEqual(view["paid"]["value"], "")
                    self.assertEqual([p["tx_hash"] for p in two["payments"]], TX[:5])
                three, retries = refresh(stage, fresh, two, TX)
                self.assertEqual([c[0] for c in retries], [TX[3], *TX[:3]])
                self.assertEqual(funding.presentation(row(stage, three), stage)["paid"]["value"], "76.25")
                self.assertEqual(refresh(stage, fresh, three), (three, []))

    def test_round_robin_does_not_change_review_version(self):
        for stage in ("In-Progress", "Completion"):
            with self.subTest(stage=stage):
                prior, seen = None, []
                for _ in range(3):
                    data, calls = refresh(stage, posts(stage, 6), prior)
                    seen.extend(c[0] for c in calls)
                    project = row(stage, data)
                    versions = (tracking_review._review(project, stage, True)["version"],
                                funding.presentation(project, stage, can_review=True)["version"])
                    if prior is not None:
                        self.assertEqual(prior, data)
                        self.assertEqual(versions, previous_versions)
                    prior, previous_versions = data, versions
                self.assertEqual(seen, TX * 2)

    def test_new_hash_precedes_failed_retries_and_edits_invalidate_proof(self):
        for stage in ("In-Progress", "Completion"):
            with self.subTest(stage=stage):
                first, _ = refresh(stage, posts(stage, 4))
                second, calls = refresh(stage, posts(stage), first, [TX[4]])
                self.assertEqual(calls[0][0], TX[4])
                changed = posts(stage)
                changed[-1]["cooked"] = changed[-1]["cooked"].replace(TX[4], TX[5])
                third, calls = refresh(stage, changed, second)
                self.assertEqual(calls[0][0], TX[5])
                self.assertNotIn(TX[4], str(third))
                self.assertEqual(funding.presentation(row(stage, third), stage)["verified_count"], 0)
                paid, _ = refresh(stage, posts(stage, 1), succeed=TX)
                replaced, calls = refresh(stage, posts(stage, 1, OTHER), paid)
                self.assertEqual(calls[0][1], OTHER)
                self.assertEqual(funding.presentation(row(stage, replaced), stage)["verified_count"], 0)

    def test_an_address_published_later_does_not_rewrite_a_prior_floor(self):
        items = posts("In-Progress", 2)
        items.append(dict(post_number=5, username="creator", cooked=OTHER))
        items[-2]["post_number"] = 6
        data, calls = refresh("In-Progress", items, succeed=TX)
        self.assertEqual(calls, [(TX[0], ADDRESS, "")])
        self.assertEqual(set(funding_evidence.verified(TOPIC, row("In-Progress", data))), {TX[0]})
        self.assertEqual(refresh("In-Progress", items, data), (data, []))

    def test_ambiguous_recipient_invalidates_automatic_proof_without_rpc(self):
        for stage in ("In-Progress", "Completion"):
            with self.subTest(stage=stage):
                paid, _ = refresh(stage, posts(stage, 1), succeed=TX)
                fresh = posts(stage, 1, ADDRESS + " " + OTHER)
                revised, calls = refresh(stage, fresh, paid, TX)
                self.assertEqual(calls, [])
                self.assertEqual(refresh(stage, fresh, revised, TX), (revised, []))
                restored, _ = refresh(stage, posts(stage, 1), revised, TX)
                self.assertEqual(restored, paid)
                view = funding.presentation(row(stage, revised), stage)
                self.assertEqual(view["verified_count"], 0)
                self.assertEqual(view["paid"]["value"], "")
                self.assertTrue(view["paid"]["conflict"])

    def test_continuous_new_candidates_do_not_starve_old_unresolved_receipts(self):
        candidates = {i: i for i in range(8)}
        def attempt(resume):
            return receipt_retry.batch("stream", "Completion", candidates, resume=resume)

        self.assertEqual(attempt(False), [0, 1, 2, 3])
        retry_order = []
        for i in range(8, 40, 4):
            candidates.update({n: n for n in range(i, i + 4)})
            selected = attempt(True)
            self.assertEqual(selected[:3], list(range(i, i + 3)))
            retry_order.append(selected[-1])
        self.assertEqual(retry_order, [4, 5, 6, 7, 0, 1, 2, 3])

    def test_closeout_rechecks_supporting_notice_at_its_original_floor(self):
        active = posts("In-Progress", 1)
        notices, _ = refresh("In-Progress", active, succeed=TX)
        for stage in ("Completion", "Closure"):
            with self.subTest(stage=stage), patch.object(tracking_chain, "verify", side_effect=AssertionError):
                report = posts(stage, 1)[-1]
                later = dict(post_number=5, username="creator", cooked=OTHER)
                data = payouts.capture([*active, later, report], TOPIC, stage, notices=notices)
                self.assertEqual(data["payments"][0]["value"], PROOF["amount"])
                changed = posts("In-Progress", 1, ADDRESS + " " + OTHER)
                data = payouts.capture([*changed, report], TOPIC, stage, notices=notices)
                self.assertNotIn("value", data["payments"][0])
                self.assertTrue(funding.presentation(row(stage, data), stage)["paid"]["conflict"])
