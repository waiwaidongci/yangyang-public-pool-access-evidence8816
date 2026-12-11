"""Renewal records and reception-scope rules for the visitor group desk."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from service.application import Application
from service.domain import credentials, workflow
from service.errors import ServiceError


class ReceptionCase(unittest.TestCase):
    desk = "elm-reception"

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.app = Application(Path(temporary.name) / "reception.sqlite",
                               workflow.configure, workflow.ACTIONS,
                               workflow.REPLAY_ACTIONS, workflow.READ_ACTIONS)
        self.counters = ["north-counter", "south-counter"]
        self.groups = [f"elm-team-{i}" for i in range(1, 7)]
        self.attendants = [f"librarian-{i}" for i in range(1, 7)]
        self.seed_roster()

    def call(self, action, **data):
        return self.app.dispatch(action, data)[0]

    def expect_error(self, action, status, code, **data):
        with self.assertRaises(ServiceError) as caught:
            self.call(action, **data)
        self.assertEqual((caught.exception.status, caught.exception.code), (status, code))

    def seed_roster(self):
        for counter in self.counters:
            self.call("register-reception-counter", desk=self.desk, counter=counter)
        for group in self.groups:
            self.call("register-visitor-group", desk=self.desk, visitor_group=group)
        for attendant in self.attendants:
            self.call("register-reception-attendant", desk=self.desk, attendant=attendant)

    def full_credential(self, attendant, effective=1, expires=100):
        entries = [{"kind": "register", "visitor_group": group, "counter": counter}
                   for group in self.groups for counter in self.counters]
        return self.call("issue-reception-credential", desk=self.desk, attendant=attendant,
                         effective=effective, expires=expires, entries=entries)

    def entry(self, kind, group, counter):
        return {"kind": kind, "visitor_group": group, "counter": counter}


class CredentialTests(ReceptionCase):
    def test_renewal_records_actual_counter_gains_and_losses(self):
        self.call("issue-reception-credential", desk=self.desk, attendant="librarian-1",
                  effective=1, expires=30, entries=[
                      self.entry("register", "elm-team-1", "north-counter"),
                      self.entry("accept", "elm-team-2", "north-counter"),
                      self.entry("transfer", "elm-team-3", "south-counter"),
                  ])
        result = self.call("renew-reception-credential", desk=self.desk, attendant="librarian-1",
                           expected_version=1, effective=20, expires=60, entries=[
                               self.entry("register", "elm-team-1", "north-counter"),
                               self.entry("accept", "elm-team-2", "north-counter"),
                               self.entry("accept", "elm-team-4", "north-counter"),
                           ])
        self.assertEqual(result["changes"], [
            {"counter": "north-counter", "added": ["elm-team-4"], "removed": []},
        ])
        # The transferred-out group was never effective, so it is not a recorded loss.
        self.assertEqual(result["added_counters"], ["north-counter"])
        self.assertEqual(result["removed_counters"], [])

    def test_transfer_out_is_recorded_as_a_loss(self):
        self.call("issue-reception-credential", desk=self.desk, attendant="librarian-2",
                  effective=1, expires=30, entries=[
                      self.entry("accept", "elm-team-1", "north-counter"),
                      self.entry("register", "elm-team-2", "south-counter"),
                  ])
        result = self.call("renew-reception-credential", desk=self.desk, attendant="librarian-2",
                           expected_version=1, effective=20, expires=60, entries=[
                               self.entry("accept", "elm-team-1", "north-counter"),
                               self.entry("transfer", "elm-team-2", "south-counter"),
                           ])
        self.assertEqual(result["changes"], [
            {"counter": "south-counter", "added": [], "removed": ["elm-team-2"]},
        ])

    def test_extension_only_records_no_change_on_overlap_day(self):
        entries = [self.entry("register", "elm-team-1", "north-counter")]
        self.call("issue-reception-credential", desk=self.desk, attendant="librarian-3",
                  effective=1, expires=30, entries=entries)
        result = self.call("renew-reception-credential", desk=self.desk, attendant="librarian-3",
                           expected_version=1, effective=20, expires=90, entries=entries)
        self.assertEqual(result["changes"], [])
        record = self.call("read-renewal-record", desk=self.desk, attendant="librarian-3", day=25)
        renewal = record["renewals"][0]
        self.assertTrue(renewal["both_valid"])
        self.assertEqual(renewal["added"], [])
        self.assertEqual(renewal["removed"], [])

    def test_both_valid_false_when_day_falls_outside_old_credential(self):
        entries = [self.entry("register", "elm-team-1", "north-counter")]
        self.call("issue-reception-credential", desk=self.desk, attendant="librarian-4",
                  effective=1, expires=10, entries=entries)
        self.call("renew-reception-credential", desk=self.desk, attendant="librarian-4",
                  expected_version=1, effective=20, expires=40, entries=entries)
        record = self.call("read-renewal-record", desk=self.desk, attendant="librarian-4", day=15)
        self.assertFalse(record["renewals"][0]["both_valid"])
        self.assertFalse(self.call("read-renewal-record", desk=self.desk,
                                   attendant="librarian-4", day=25)["renewals"][0]["both_valid"])

    def test_renewal_requires_current_version_and_replays_identical_terms(self):
        entries = [self.entry("register", "elm-team-1", "north-counter")]
        self.call("issue-reception-credential", desk=self.desk, attendant="librarian-5",
                  effective=1, expires=30, entries=entries)
        body = dict(desk=self.desk, attendant="librarian-5", expected_version=1,
                    effective=20, expires=60, entries=entries)
        first = self.call("renew-reception-credential", **body)
        again = self.call("renew-reception-credential", **body)
        self.assertEqual(first["version"], again["version"])
        # A stale view carrying different terms is rejected rather than silently applied.
        self.expect_error("renew-reception-credential", 409, "credential_moved",
                          desk=self.desk, attendant="librarian-5", expected_version=1,
                          effective=20, expires=60,
                          entries=[self.entry("register", "elm-team-2", "north-counter")])
        # An identical retried request still replays against the stored version.
        self.assertEqual(self.call("renew-reception-credential", **body)["version"], 2)
        # A genuinely new renewal against the current version succeeds.
        self.call("renew-reception-credential", desk=self.desk, attendant="librarian-5",
                  expected_version=2, effective=50, expires=80, entries=entries)
        # After moving to version 3, any version-2 request is stale.
        self.expect_error("renew-reception-credential", 409, "credential_moved",
                          desk=self.desk, attendant="librarian-5", expected_version=2,
                          effective=20, expires=60,
                          entries=[self.entry("register", "elm-team-2", "north-counter")])
        self.expect_error("renew-reception-credential", 409, "credential_moved",
                          desk=self.desk, attendant="librarian-5", expected_version=1,
                          effective=50, expires=80, entries=entries)

    def test_unknown_roster_party_and_bad_entries_are_rejected(self):
        self.expect_error("issue-reception-credential", 404, "attendant_unknown",
                          desk=self.desk, attendant="stranger", effective=1, expires=10, entries=[])
        self.expect_error("issue-reception-credential", 422, "invalid_action_input",
                          desk=self.desk, attendant="librarian-1", effective=1, expires=10, entries=[])
        self.expect_error("issue-reception-credential", 422, "invalid_action_input",
                          desk=self.desk, attendant="librarian-1", effective=10, expires=10,
                          entries=[self.entry("register", "elm-team-1", "north-counter")])
        self.expect_error("issue-reception-credential", 422, "invalid_action_input",
                          desk=self.desk, attendant="librarian-1", effective=1, expires=10,
                          entries=[self.entry("loan", "elm-team-1", "north-counter")])

    def test_scope_inspection_tracks_live_credential_version(self):
        self.full_credential("librarian-6", 1, 30)
        scope = self.call("inspect-reception-scope", desk=self.desk,
                          attendant="librarian-6", day=10)
        self.assertEqual(scope["version"], 1)
        self.call("renew-reception-credential", desk=self.desk, attendant="librarian-6",
                  expected_version=1, effective=25, expires=80,
                  entries=[{"kind": "register", "visitor_group": "elm-team-1",
                            "counter": "north-counter"}])
        narrow = self.call("inspect-reception-scope", desk=self.desk,
                           attendant="librarian-6", day=40)
        self.assertEqual(narrow["version"], 2)
        self.assertEqual(narrow["scope"], {"north-counter": ["elm-team-1"]})
        self.expect_error("inspect-reception-scope", 403, "credential_unavailable",
                          desk=self.desk, attendant="librarian-6", day=90)

    def test_twenty_batches_of_six_queries_finish_under_100_ms_each(self):
        for attendant in self.attendants:
            entries = []
            for group in self.groups:
                entries.append(self.entry("register", group, "north-counter"))
            self.call("issue-reception-credential", desk=self.desk, attendant=attendant,
                      effective=1, expires=40, entries=entries)
            self.call("renew-reception-credential", desk=self.desk, attendant=attendant,
                      expected_version=1, effective=30, expires=90, entries=entries)

        # The desk keeps persistent worker threads; warm their dedicated connections first.
        pool = ThreadPoolExecutor(max_workers=6)
        self.addCleanup(pool.shutdown)
        list(pool.map(
            lambda attendant: self.call("read-renewal-record", desk=self.desk,
                                        attendant=attendant, day=35),
            self.attendants))

        def one_batch():
            start = time.perf_counter()
            answers = list(pool.map(
                lambda attendant: self.call("read-renewal-record", desk=self.desk,
                                            attendant=attendant, day=35),
                self.attendants))
            elapsed = (time.perf_counter() - start) * 1000
            self.assertEqual(len(answers), 6)
            self.assertTrue(all(answer["renewals"][0]["both_valid"] for answer in answers))
            return elapsed

        timings = [one_batch() for _ in range(20)]
        self.assertLess(max(timings), 100.0, f"slowest batch took {max(timings):.2f}ms")

    def test_scope_collapse_helper(self):
        scope = credentials.effective_scope([
            {"kind": "register", "visitor_group": "g1", "counter": "c1"},
            {"kind": "accept", "visitor_group": "g2", "counter": "c1"},
            {"kind": "transfer", "visitor_group": "g1", "counter": "c1"},
            {"kind": "register", "visitor_group": "g3", "counter": "c2"},
        ])
        self.assertEqual(scope, {"c1": {"g2"}, "c2": {"g3"}})
