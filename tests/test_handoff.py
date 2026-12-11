"""Shift scheduling, live qualification re-matching and concurrent sign-offs."""
from concurrent.futures import ThreadPoolExecutor

from tests.test_credentials import ReceptionCase


class HandoffCase(ReceptionCase):
    def setUp(self):
        super().setUp()
        self.day = 50
        for attendant in self.attendants:
            self.full_credential(attendant, 1, 100)

    def shift_data(self, group_prefs=None, attendant_prefs=None, counter="north-counter"):
        documents = [{"document": f"doc-{i}", "visitor_group": self.groups[i - 1],
                      "counter": counter} for i in range(1, 7)]
        group_prefs = group_prefs or {
            group: [[self.attendants[i]], [self.attendants[(i + 1) % 6]]]
            for i, group in enumerate(self.groups)
        }
        attendant_prefs = attendant_prefs or {
            attendant: [[self.groups[i]], [self.groups[(i + 1) % 6]]]
            for i, attendant in enumerate(self.attendants)
        }
        return {"desk": self.desk, "shift": "morning", "day": self.day,
                "groups": self.groups, "attendants": self.attendants,
                "group_preferences": group_prefs,
                "attendant_preferences": attendant_prefs, "documents": documents}

    def open_shift(self, **overrides):
        data = self.shift_data(**overrides)
        return self.call("open-handoff-shift", **data)

    def doc_of(self, group):
        return f"doc-{self.groups.index(group) + 1}"


class ShiftTests(HandoffCase):
    def test_full_roster_schedules_every_document_and_lists_assignments(self):
        shift = self.open_shift()
        self.assertEqual(shift["handed_off"], 6)
        self.assertEqual(shift["waiting_documents"], [])
        self.assertEqual(len(shift["remaining_schedule"]), 6)
        assigned = {entry["visitor_group"] for entry in shift["remaining_schedule"]}
        self.assertEqual(assigned, set(self.groups))
        self.assertTrue(all(entry["group_first_choice"] for entry in shift["remaining_schedule"]))

    def test_schedule_respects_counter_qualification(self):
        # librarian-1 loses north-counter scope before the shift day.
        self.call("renew-reception-credential", desk=self.desk, attendant="librarian-1",
                  expected_version=1, effective=40, expires=90,
                  entries=[{"kind": "register", "visitor_group": group,
                            "counter": "south-counter"} for group in self.groups])
        group_prefs = {
            "elm-team-1": [["librarian-1"]],  # only acceptable attendant is unqualified
        }
        for group in self.groups[1:]:
            group_prefs[group] = [["librarian-1"], [a for a in self.attendants if a != "librarian-1"]]
        attendant_prefs = {attendant: [list(self.groups)] for attendant in self.attendants}
        shift = self.open_shift(group_prefs=group_prefs, attendant_prefs=attendant_prefs)
        self.assertNotIn("librarian-1",
                         {entry["attendant"] for entry in shift["remaining_schedule"]})
        self.assertEqual(len(shift["remaining_schedule"]), 5)
        self.assertEqual(shift["waiting_documents"], ["doc-1"])

    def test_groups_without_mutual_edges_stay_waiting(self):
        # Only elm-team-1 is willing to name attendants; the other five documents wait.
        group_prefs = {group: ([[self.attendants[0]]] if group == "elm-team-1" else [])
                       for group in self.groups}
        attendant_prefs = {attendant: [list(self.groups)] for attendant in self.attendants}
        shift = self.open_shift(group_prefs=group_prefs, attendant_prefs=attendant_prefs)
        self.assertEqual(len(shift["remaining_schedule"]), 1)
        self.assertEqual(sorted(shift["waiting_documents"]),
                         [f"doc-{i}" for i in range(2, 7)])

    def test_open_shift_is_idempotent_but_rejects_roster_conflict(self):
        first = self.open_shift()
        again = self.open_shift()
        self.assertEqual(first["schedule"], again["schedule"])
        data = self.shift_data()
        data["shift"] = "morning"
        data["day"] = 51
        self.expect_error("open-handoff-shift", 409, "shift_conflict", **data)

    def test_preference_profiles_must_cover_the_whole_roster(self):
        data = self.shift_data()
        del data["group_preferences"]["elm-team-1"]
        self.expect_error("open-handoff-shift", 422, "invalid_action_input", **data)

    def test_sign_off_removes_both_parties_and_reschedules_the_rest(self):
        shift = self.open_shift()
        first = shift["remaining_schedule"][0]
        signed = self.call("sign-handoff-document", desk=self.desk, shift="morning",
                           document=self.doc_of(first["visitor_group"]),
                           attendant=first["attendant"])
        self.assertFalse(signed["replayed"])
        view = self.call("read-handoff-shift", desk=self.desk, shift="morning")
        self.assertEqual(len(view["signed"]), 1)
        self.assertEqual(view["signed"][0]["document"], self.doc_of(first["visitor_group"]))
        self.assertEqual(len(view["remaining_schedule"]), 5)
        remaining_groups = {entry["visitor_group"] for entry in view["remaining_schedule"]}
        remaining_attendants = {entry["attendant"] for entry in view["remaining_schedule"]}
        self.assertNotIn(first["visitor_group"], remaining_groups)
        self.assertNotIn(first["attendant"], remaining_attendants)
        self.assertEqual(view["handed_off"], 6)

    def test_retrying_the_same_sign_off_returns_the_same_receipt_once(self):
        shift = self.open_shift()
        pair = shift["remaining_schedule"][0]
        body = dict(desk=self.desk, shift="morning",
                    document=self.doc_of(pair["visitor_group"]), attendant=pair["attendant"])
        first, replayed = self.app.dispatch("sign-handoff-document", body, "sign-retry")
        second, replayed_again = self.app.dispatch("sign-handoff-document", body, "sign-retry")
        self.assertFalse(replayed)
        self.assertTrue(replayed_again)
        self.assertEqual(first["receipt"], second["receipt"])
        with self.app.storage.connection() as db:
            count = db.execute("SELECT COUNT(*) FROM handoff_signoffs").fetchone()[0]
        self.assertEqual(count, 1)
        # Retrying without an idempotency key still returns the same single receipt.
        third, _ = self.app.dispatch("sign-handoff-document", body)
        self.assertTrue(third["replayed"])
        self.assertEqual(third["receipt"], first["receipt"])

    def test_document_cannot_be_signed_twice_by_different_attendants(self):
        shift = self.open_shift()
        pair = shift["remaining_schedule"][0]
        self.call("sign-handoff-document", desk=self.desk, shift="morning",
                  document=self.doc_of(pair["visitor_group"]), attendant=pair["attendant"])
        other = next(entry for entry in shift["remaining_schedule"][1:])
        self.expect_error("sign-handoff-document", 409, "document_signed",
                          desk=self.desk, shift="morning",
                          document=self.doc_of(pair["visitor_group"]),
                          attendant=other["attendant"])

    def test_late_renewal_can_invalidate_a_scheduled_handoff(self):
        shift = self.open_shift()
        pair = next(entry for entry in shift["remaining_schedule"]
                    if entry["attendant"] == "librarian-2")
        # A late, narrower credential arrives before librarian-2 signs.
        self.call("renew-reception-credential", desk=self.desk, attendant="librarian-2",
                  expected_version=1, effective=45, expires=90,
                  entries=[{"kind": "register", "visitor_group": "elm-team-6",
                            "counter": "north-counter"}])
        self.expect_error("sign-handoff-document", 409, "handoff_not_scheduled",
                          desk=self.desk, shift="morning",
                          document=self.doc_of(pair["visitor_group"]),
                          attendant="librarian-2")
        view = self.call("read-handoff-shift", desk=self.desk, shift="morning")
        self.assertNotIn("librarian-2",
                         {entry["attendant"] for entry in view["remaining_schedule"]})

    def test_signed_receipt_reads_back_original_party_even_after_renewal(self):
        shift = self.open_shift()
        pair = shift["remaining_schedule"][0]
        signed = self.call("sign-handoff-document", desk=self.desk, shift="morning",
                           document=self.doc_of(pair["visitor_group"]),
                           attendant=pair["attendant"])
        self.call("renew-reception-credential", desk=self.desk, attendant=pair["attendant"],
                  expected_version=1, effective=45, expires=90,
                  entries=[{"kind": "register", "visitor_group": "elm-team-6",
                            "counter": "south-counter"}])
        view = self.call("read-handoff-shift", desk=self.desk, shift="morning")
        stored = view["signed"][0]
        self.assertEqual(stored["receipt"], signed["receipt"])
        self.assertEqual(stored["attendant"], pair["attendant"])
        receipt = self.call("read-handoff-receipt", desk=self.desk, shift="morning",
                            receipt=signed["receipt"])
        self.assertEqual(receipt["attendant"], pair["attendant"])
        self.assertEqual(receipt["document"], self.doc_of(pair["visitor_group"]))

    def test_concurrent_sign_offs_hand_each_document_out_once(self):
        shift = self.open_shift()
        pair = shift["remaining_schedule"][0]
        body = dict(desk=self.desk, shift="morning",
                    document=self.doc_of(pair["visitor_group"]), attendant=pair["attendant"])

        def attempt(seed):
            return self.app.dispatch("sign-handoff-document", body, f"sign-{seed}")

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(attempt, range(2)))
        receipts = {result["receipt"] for result, _ in outcomes}
        self.assertEqual(len(receipts), 1)
        with self.app.storage.connection() as db:
            count = db.execute("SELECT COUNT(*) FROM handoff_signoffs").fetchone()[0]
        self.assertEqual(count, 1)

    def test_concurrent_attendants_cannot_grab_the_same_document(self):
        shift = self.open_shift()
        target_group = shift["remaining_schedule"][0]["visitor_group"]
        first, second = shift["remaining_schedule"][0], shift["remaining_schedule"][1]
        self.call("sign-handoff-document", desk=self.desk, shift="morning",
                  document=self.doc_of(target_group), attendant=first["attendant"])
        # The second attendant's late attempt on the same document must not hand it out again.
        self.expect_error("sign-handoff-document", 409, "document_signed",
                          desk=self.desk, shift="morning",
                          document=self.doc_of(target_group),
                          attendant=second["attendant"])
        with self.app.storage.connection() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM handoff_signoffs WHERE document=?",
                (self.doc_of(target_group),)).fetchone()[0]
        self.assertEqual(count, 1)

    def test_busy_attendant_cannot_take_a_second_document(self):
        shift = self.open_shift()
        first, second = shift["remaining_schedule"][0], shift["remaining_schedule"][1]
        self.call("sign-handoff-document", desk=self.desk, shift="morning",
                  document=self.doc_of(first["visitor_group"]), attendant=first["attendant"])
        self.expect_error("sign-handoff-document", 409, "attendant_busy",
                          desk=self.desk, shift="morning",
                          document=self.doc_of(second["visitor_group"]),
                          attendant=first["attendant"])

    def test_unknown_shift_and_receipt_are_not_found(self):
        self.expect_error("read-handoff-shift", 404, "shift_unknown",
                          desk=self.desk, shift="missing")
        self.expect_error("read-handoff-receipt", 404, "receipt_unknown",
                          desk=self.desk, shift="morning", receipt="0" * 64)
