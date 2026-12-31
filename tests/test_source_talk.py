"""Structural fault injection around public PayMOD / WarSpore observations."""
import unittest
from urllib.parse import parse_qs, urlsplit

from tools import source_talk as talk


# PayMOD #11421 (public stream on 2026-12-29). #2 is not part of that index.
def paymod():
    ids = [28051, 28389, 28402, 28453, 28454, 28688]
    posts = [dict(id=pid, topic_id=11421, post_number=n,
                  username="xingtianchunyan" if n in (3, 5) else "hardik",
                  cooked=text) for pid, n, text in zip(ids, [1, 3, 4, 5, 6, 7],
                  ["PayMOD", "Hi @hardik", "Thank you", "The first installment",
                   "I confirm", "Hi @xingtianchunyan"])]
    return dict(id=11421, posts_count=6, highest_post_number=7,
                post_stream=dict(posts=posts, stream=ids))


def listing(*ids, more=None):
    return {"topic_list": dict(topics=[dict(id=i) for i in ids], more_topics_url=more)}


class TalkDiscovery(unittest.TestCase):
    def test_independent_union_preserves_channels_and_search_page_numbers(self):
        def hits(tid, pid, more):
            return dict(grouped_search_result=dict(term="Spark", post_ids=[pid],
                                                    more_full_page_results=more),
                        topics=[dict(id=tid)], posts=[dict(id=pid, topic_id=tid)])
        by_path = {
            talk._CATEGORY: listing(9700, more="/c/daos-funding/spark-program/77?page=1"),
            talk._CATEGORY + "?page=1": listing(11421),
            "/tag/Spark-Program.json": listing(9700),
            "/search.json?q=Spark": hits(9700, 21446, True),
            "/search.json?q=Spark&page=2": hits(10100, 23001, None),
        }
        result = talk.discover(lambda url: by_path[url.removeprefix(talk.TALK_ORIGIN)],
                               tags=("Spark-Program",), queries=("Spark",))
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["topics"], {
            "9700": ["category:77", "tag:Spark-Program", "search:Spark"],
            "11421": ["category:77"], "10100": ["search:Spark"],
        })
        self.assertEqual(result["pages"]["category:77"], 2)

    def test_limit_cycle_overlap_error_and_lost_search_hit_cannot_pass(self):
        def run(*responses):
            it = iter(responses)
            result = talk.discover(lambda _: next(it), tags=(), queries=(), max_pages=len(responses))
            return [i["code"] for i in result["issues"]]
        start = listing(11421, more="/c/x?page=1")
        self.assertEqual(run(start), ["page_limit"])
        self.assertEqual(run(start, listing(11421)), ["repeated_or_empty_page"])
        self.assertEqual(run(start, listing(11421, 9700)), ["overlapping_page"])
        self.assertEqual(run(start, {}), ["invalid_page"])
        self.assertEqual(run(listing(1, more="/c/x?page=3")), ["invalid_page"])
        self.assertEqual(run(listing(None)), ["invalid_page"])
        response = iter([listing(), dict(grouped_search_result=dict(term="Spark", post_ids=[5]),
                                         topics=[], posts=[])])
        self.assertEqual(talk.discover(lambda _: next(response), tags=(), queries=("Spark",))
                         ["issues"], [dict(code="invalid_page", source="search:Spark", page=1)])

    def test_partial_source_failure_does_not_erase_other_channels(self):
        def fetch(url):
            if "/tag/" in url:
                raise ValueError
            return listing(11421)
        result = talk.discover(fetch, tags=("Pending",), queries=())
        self.assertEqual(result["topics"], {"11421": ["category:77"]})
        self.assertEqual(result["issues"][0]["source"], "tag:Pending")

    def test_direct_links_and_warspore_backlinks_without_recommendations(self):
        topic = dict(id=9700, suggested_topics=[dict(id=555)], post_stream=dict(posts=[
            dict(cooked='<a href="/t/9699/1">ZH</a><a href="/t/9700">self</a>'
                        '<a href="https://other.invalid/t/14">elsewhere</a>',
                 link_counts=[dict(reflection=True, url="https://talk.nervos.org/t/"
                                   "dis-warspore-saga-a-fully-on-chain-card-game-for-ckb-btc/10100")]),
            dict(hidden=True, cooked='<a href="/t/456">hidden</a>')]))
        self.assertEqual(talk.links(topic), {"9699", "10100"})


class TalkCapture(unittest.TestCase):
    def test_sparse_ids_fetch_missing_only_and_reassemble_order(self):
        data = paymod()
        posts = data["post_stream"]["posts"]
        data["post_stream"]["posts"] = posts[:3]

        def fetch(url):
            if url.endswith("/11421.json"):
                return data
            self.assertEqual(parse_qs(urlsplit(url).query),
                             {"post_ids[]": ["28453", "28454", "28688"]})
            return dict(post_stream=dict(posts=posts[:2:-1]))
        result = talk.collect(fetch, 11421)
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["post_stream"]["posts"], posts)
        self.assertEqual(len(data["post_stream"]["posts"]), 3)

    def test_failed_batch_window_fallback_and_conflicting_versions(self):
        data = paymod()
        data["post_stream"]["posts"].pop()
        window = paymod()

        def fetch(url):
            if "/posts.json" in url:
                raise ValueError
            return window if url.endswith("/7.json") else data
        self.assertEqual(talk.collect(fetch, "11421")["issues"], [])
        window["post_stream"]["posts"][1]["cooked"] = "edited"
        self.assertEqual(talk.collect(fetch, "11421")["issues"][0]["code"], "version_conflict")
        window["post_stream"]["stream"].pop()
        self.assertEqual(talk.collect(fetch, "11421")["issues"][0]["code"], "changed_index")

    def test_missing_wrong_topic_duplicate_id_or_floor_stay_incomplete(self):
        for field, changed, code in [("topic_id", 9700, "unexpected_post"),
                                     ("id", 28051, "unexpected_post"),
                                     ("post_number", 1, "duplicate_floor")]:
            data = paymod()
            data["post_stream"]["posts"][-1][field] = changed

            def fetch(url):
                if url.endswith("/11421.json"):
                    return data
                raise ValueError
            issues = talk.collect(fetch, "11421")["issues"]
            self.assertEqual(issues[0]["code"], code)
            self.assertIn(dict(code="missing_posts", topic="11421", ids=[28688]), issues)

    def test_restricted_counts_only_and_invalid_index_blocks(self):
        data = paymod()
        data["post_stream"]["posts"][-1].update(post_type=3, cooked="")
        data["posts_count"] -= 1
        result = talk.collect(lambda _: data, "11421")
        self.assertEqual(result["issues"], [])
        self.assertTrue(talk.restricted(result["post_stream"]["posts"][-1]))
        data["post_stream"]["stream"].append(28051)
        self.assertEqual(talk.collect(lambda _: data, 11421)["issues"][0]["code"],
                         "invalid_topic_or_index")
        with self.assertRaises(ValueError):
            talk.collect(lambda _: self.fail("invalid ID reached transport"), "11421?x=1")


class TalkRevisions(unittest.TestCase):
    def setUp(self):
        self.topic = paymod()
        for post in self.topic["post_stream"]["posts"]:
            post.update(version=1, can_view_edit_history=False)
        self.post = self.topic["post_stream"]["posts"][0]
        self.post.update(version=5, can_view_edit_history=True)
        self.calls = []

    def fetch(self, url):
        self.calls.append(url)
        n = int(url.split("/")[-1].split(".")[0])
        return dict(post_id=28051, current_version=n, current_revision=n, last_revision=5,
                    first_revision=2, previous_revision=n-1 if n > 2 else None,
                    next_revision=n+1 if n < 5 else None, version_count=5,
                    previous_hidden=False, current_hidden=False,
                    username="hardik", created_at=f"2026-12-1{n}T00:00:00Z",
                    body_changes=dict(inline="diff test"))

    def replay(self, fetch):
        return talk.revisions(fetch, {"11421": self.topic})

    def test_order_and_diff_digest(self):
        result = self.replay(self.fetch)
        self.assertEqual((result["expected"], result["checked"], result["missing"]), (4, 4, 0))
        self.assertEqual(result["issues"], [])
        self.assertEqual([i["version"] for i in result["items"]], [5, 4, 3, 2])
        self.assertNotIn("diff test", str(result))
        self.assertEqual(result, self.replay(self.fetch))

    def test_inaccessible_or_hidden_history_not_requested(self):
        self.post["can_view_edit_history"] = False
        self.assertEqual(self.replay(self.fetch)["issues"][0]["code"], "restricted_history")
        self.post.update(hidden=True, can_view_edit_history=True)
        self.assertEqual(self.replay(self.fetch)["expected"], 0)
        self.assertEqual(self.calls, [])

    def test_stop_at_first_gap_without_guessing_older_versions(self):
        for field, value, code in [("previous_hidden", True, "hidden_revision"),
                                   ("previous_revision", 1, "revision_chain_mismatch"),
                                   ("post_id", 1, "revision_chain_mismatch"),
                                   ("created_at", "bad", "invalid_revision")]:
            self.calls.clear()

            def bad(url):
                data = self.fetch(url)
                if data["current_revision"] == 4:
                    data[field] = value
                return data
            result = self.replay(bad)
            self.assertEqual(result["issues"][0]["code"], code)
            self.assertEqual((result["checked"], result["missing"], len(self.calls)), (1, 3, 2))

    def test_unavailable_edit_keeps_its_denominator(self):
        def blocked(_):
            raise ValueError("HTTP 403")
        report = self.replay(blocked)
        self.assertEqual(report["issues"][0]["code"], "restricted_history")
        self.assertEqual(report["missing"], 4)
        self.topic["issues"] = [dict(code="invalid_topic_or_index")]
        self.assertEqual(self.replay(self.fetch)["issues"][0]["code"], "incomplete_topic")


class TalkFreshness(unittest.TestCase):
    def test_search_and_largest_list_counts_guard_against_stale_topic(self):
        data = paymod()
        pages = iter([dict(topic_list=dict(topics=[dict(id=11421, posts_count=6,
                                                       highest_post_number=6)])),
                      dict(grouped_search_result=dict(term="Spark", post_ids=[28688]),
                           topics=[dict(id=11421, posts_count=5, highest_post_number=6)],
                           posts=[dict(id=28688, topic_id=11421)])])
        discovery = talk.discover(lambda _: next(pages), tags=(), queries=("Spark",))
        self.assertEqual(talk.listing_issues(discovery, {"11421": data}), [])
        self.assertEqual(talk.listing_issues(discovery, {})[0]["code"], "no_listing_comparison")
        data["post_stream"]["posts"].pop()
        data.update(posts_count=5, highest_post_number=6)
        issues = talk.listing_issues(discovery, {"11421": data})
        self.assertEqual([i["code"] for i in issues], ["stale_topic", "missing_search_hit"])
        self.assertEqual(issues[-1]["ids"], [28688])

    def test_non_public_topic_and_invalid_body_cannot_be_used(self):
        for changed in (dict(visible=False), dict(archetype="private_message"),
                        dict(deleted_at="2026-12-29")):
            topic = {**paymod(), **changed}
            data = talk.collect(lambda _: topic, "11421")
            self.assertTrue(data["issues"])
            self.assertFalse(data["post_stream"]["posts"])
        topic = paymod()
        topic["post_stream"]["posts"][0]["cooked"] = ["wrong"]
        self.assertEqual(talk.collect(lambda _: topic, "11421")["issues"][0]["code"],
                         "empty_public_post")

    def test_quote_only_topic_reference(self):
        topic = paymod()
        topic["post_stream"]["posts"][0]["cooked"] = '<aside data-topic="9700"></aside>'
        self.assertEqual(talk.links(topic), {"9700"})


class AddressMentions(unittest.TestCase):
    def test_paired_changes_across_diff_tags_never_join_different_cells(self):
        from hashlib import sha256
        from spark_web import chain, ledger_proof
        first = chain.MAIN_WALLET_ADDRESS
        main = ledger_proof.canonical_address("mainnet", first)
        second = "0x" + "aB" * 20
        txid = "0x" + "cd" * 32
        diff = dict(body_changes=dict(side_by_side_markdown=(
            '<table><tr><td class="--previous diff-del">' + first[:6] +
            '<del>' + first[6:] + '</del></td><td class="--current diff-ins">'
            + second[:7] + '<ins>' + second[7:] + '</ins> ' + txid + '</td></tr>'
            '<tr><td class="--previous">' + second[:6] + '</td></tr>'
            '<tr><td class="--previous">' + second[6:] + '</td></tr></table>')))
        self.assertEqual(talk._address_hashes(diff), dict(
            before=[sha256(main.encode()).hexdigest()],
            after=[sha256(second.lower().encode()).hexdigest()]))

    def test_unknown_format_is_not_a_negative_result(self):
        self.assertIsNone(talk._address_hashes({}))
        self.assertIsNone(talk._address_hashes(dict(body_changes=dict(
            side_by_side_markdown='<td class="--current">incomplete</td>'))))


class TalkErrors(unittest.TestCase):
    def test_inaccessible_link_preserves_http_status_not_arbitrary_messages(self):
        def fail(url):
            raise ValueError("HTTP 404" if "10402" in url else "unexpected private upstream text")
        self.assertEqual(talk.collect(fail, "10402")["issues"][0]["reason"], "HTTP 404")
        self.assertNotIn("private", str(talk.collect(fail, "10396")))

    def test_public_version_response_without_diff_is_not_content_evidence(self):
        # Ckb-probe 10008/49. Response exists, Discourse reports diff_error.
        topic = dict(id=10008, post_stream=dict(posts=[
            dict(topic_id=10008, id=23870, post_number=49, version=2,
                 can_view_edit_history=True)]))
        response = dict(post_id=23870, current_version=2, current_revision=2,
                        first_revision=2, last_revision=2, previous_revision=None,
                        next_revision=None, version_count=2, current_hidden=False,
                        previous_hidden=False, username="editor", diff_error=True,
                        created_at="2026-05-09T18:43:23.358Z", body_changes=None)
        report = talk.revisions(lambda _: response, {"10008": topic})
        self.assertEqual([report[key] for key in ("expected", "located", "checked", "missing")],
                         [1, 1, 0, 1])
        self.assertEqual(report["issues"][0]["code"], "revision_diff_unavailable")
