"""Real local HTTP requests, four fixture sessions, no external identities."""
from concurrent.futures import ThreadPoolExecutor
import threading
import unittest

import test_committee_contract as contract
import test_committee_tasks as seats


class ParallelCommittee(unittest.TestCase):
    def test_concurrent_home_views_keep_session_and_ballot_privacy(self):
        fixture = contract.CommitteeContract()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        members = {None: seats.A, "editor": seats.B, "team3": seats.C, "host": seats.HOST}
        ready = threading.Barrier(len(members))

        def read(token):
            ready.wait(timeout=10)
            return fixture.read(token=token)

        with ThreadPoolExecutor(max_workers=4) as pool:
            for token, view in zip(members, pool.map(read, members)):
                self.assertEqual(view["member"], members[token])
                self.assertEqual(view["can_vote"], token != "host")
                self.assertEqual(view["is_liaison"], token == "host")
                self.assertNotIn("PRIVATE_BALLOT", str(view))
                for group in view["tasks"].values():
                    for row in group:
                        self.assertEqual("missing" in row, token == "host")
