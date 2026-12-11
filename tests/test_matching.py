"""Stable matching engine: ties, weak stability, cardinality and first choices."""
import unittest

from service.domain import matching


def feasible_all(group, attendant):
    return True


class MatchingEngineTests(unittest.TestCase):
    def assert_stable(self, pairs, groups, attendants, group_tiers, attendant_tiers, feasible):
        group_rank = {g: {a: rank for rank, tier in enumerate(group_tiers.get(g, ())) for a in tier}
                      for g in groups}
        attendant_rank = {a: {g: rank for rank, tier in enumerate(attendant_tiers.get(a, ())) for g in tier}
                          for a in attendants}
        match_g = dict(pairs)
        match_a = {attendant: group for group, attendant in pairs}

        def prefer(rank, member, current, other):
            return other in rank[member] and (
                current not in rank[member] or rank[member][other] < rank[member][current])

        for group in groups:
            for attendant in attendants:
                if not feasible(group, attendant):
                    continue
                if attendant not in group_rank[group] or group not in attendant_rank[attendant]:
                    continue
                if match_g.get(group) == attendant:
                    continue
                if (prefer(group_rank, group, match_g.get(group), attendant)
                        and prefer(attendant_rank, attendant, match_a.get(attendant), group)):
                    self.fail(f"blocking pair {group}-{attendant} in {pairs}")

    def test_mutual_first_choices_fill_every_group(self):
        groups = [f"g{i}" for i in range(1, 5)]
        attendants = [f"a{i}" for i in range(1, 5)]
        group_tiers = {group: [[attendants[i]], *[ [a] for a in attendants if a != attendants[i] ]]
                       for i, group in enumerate(groups)}
        attendant_tiers = {attendant: [[groups[i]], *[ [g] for g in groups if g != groups[i] ]]
                           for i, attendant in enumerate(attendants)}
        pairs = matching.build_schedule(groups, attendants, group_tiers, attendant_tiers, feasible_all)
        self.assertEqual(pairs, list(zip(groups, attendants)))
        self.assert_stable(pairs, groups, attendants, group_tiers, attendant_tiers, feasible_all)

    def test_blocking_pair_is_removed_even_when_cardinality_drops(self):
        # Greedy identity matching (g1-a1, g2-a2) hides a blocking pair g2-a1.
        groups, attendants = ["g1", "g2"], ["a1", "a2"]
        group_tiers = {
            "g1": [["a1"], ["a2"]],
            "g2": [["a1"], ["a2"]],
        }
        attendant_tiers = {
            "a1": [["g2"], ["g1"]],
            "a2": [["g1"], ["g2"]],
        }
        pairs = matching.build_schedule(groups, attendants, group_tiers, attendant_tiers, feasible_all)
        self.assert_stable(pairs, groups, attendants, group_tiers, attendant_tiers, feasible_all)
        self.assertEqual(dict(pairs), {"g2": "a1", "g1": "a2"})

    def test_unmatched_beats_blocking_pair_and_empty_prefs_are_allowed(self):
        groups, attendants = ["g1", "g2"], ["a1", "a2"]
        group_tiers = {"g1": [["a1"]], "g2": [["a2"]]}
        attendant_tiers = {"a1": [["g2"]], "a2": [["g1"]]}
        pairs = matching.build_schedule(groups, attendants, group_tiers, attendant_tiers, feasible_all)
        # No mutually acceptable edge exists, so an empty schedule is the only stable one.
        self.assertEqual(pairs, [])

    def test_ties_are_indifferent_and_weakly_stable(self):
        groups, attendants = ["g1", "g2"], ["a1", "a2"]
        group_tiers = {"g1": [["a1", "a2"]], "g2": [["a1", "a2"]]}
        attendant_tiers = {"a1": [["g1", "g2"]], "a2": [["g1", "g2"]]}
        pairs = matching.build_schedule(groups, attendants, group_tiers, attendant_tiers, feasible_all)
        self.assertEqual(len(pairs), 2)
        self.assert_stable(pairs, groups, attendants, group_tiers, attendant_tiers, feasible_all)

    def test_infeasible_edges_never_pair(self):
        groups, attendants = ["g1", "g2"], ["a1", "a2"]
        tiers = {g: [list(attendants)] for g in groups}
        atiers = {a: [list(groups)] for a in attendants}

        def feasible(group, attendant):
            return not (group == "g1" and attendant == "a1")

        pairs = matching.build_schedule(groups, attendants, tiers, atiers, feasible)
        self.assertNotIn(("g1", "a1"), pairs)
        self.assertEqual(len(pairs), 2)
        self.assert_stable(pairs, groups, attendants, tiers, atiers, feasible)

    def test_first_choice_tiebreak_prefers_combined_first_choices(self):
        groups, attendants = ["g1", "g2"], ["a1", "a2"]
        # Both stable perfect matchings exist; the crossed one gives two first choices.
        group_tiers = {
            "g1": [["a2"], ["a1"]],
            "g2": [["a1"], ["a2"]],
        }
        attendant_tiers = {
            "a1": [["g2"], ["g1"]],
            "a2": [["g1"], ["g2"]],
        }
        pairs = matching.build_schedule(groups, attendants, group_tiers, attendant_tiers, feasible_all)
        self.assertEqual(dict(pairs), {"g1": "a2", "g2": "a1"})

    def test_deterministic_output_under_full_ties(self):
        groups = [f"g{i}" for i in range(1, 5)]
        attendants = [f"a{i}" for i in range(1, 5)]
        group_tiers = {g: [list(attendants)] for g in groups}
        attendant_tiers = {a: [list(groups)] for a in attendants}
        first = matching.build_schedule(groups, attendants, group_tiers, attendant_tiers, feasible_all)
        second = matching.build_schedule(groups, attendants, group_tiers, attendant_tiers, feasible_all)
        self.assertEqual(first, second)
        self.assertEqual(len(first), 4)

    def test_more_groups_than_attendants_leaves_groups_waiting(self):
        groups, attendants = ["g1", "g2", "g3"], ["a1", "a2"]
        group_tiers = {g: [list(attendants)] for g in groups}
        attendant_tiers = {a: [list(groups)] for a in attendants}
        pairs = matching.build_schedule(groups, attendants, group_tiers, attendant_tiers, feasible_all)
        self.assertEqual(len(pairs), 2)
        self.assert_stable(pairs, groups, attendants, group_tiers, attendant_tiers, feasible_all)

    def test_roster_beyond_the_cap_is_rejected(self):
        groups = [f"g{i}" for i in range(matching.MAX_SIDE + 1)]
        attendants = [f"a{i}" for i in range(matching.MAX_SIDE + 1)]
        with self.assertRaises(ValueError):
            matching.build_schedule(groups, attendants, {}, {}, feasible_all)

    def test_sparse_strict_preferences_still_choose_maximum_stable_set(self):
        # Each group only reaches two attendants, so cardinality is constrained.
        groups, attendants = ["g1", "g2", "g3", "g4"], ["a1", "a2", "a3", "a4"]
        group_tiers = {
            "g1": [["a1"], ["a2"]],
            "g2": [["a1"], ["a2"]],
            "g3": [["a3"], ["a4"]],
            "g4": [["a3"], ["a4"]],
        }
        attendant_tiers = {
            "a1": [["g2"], ["g1"]],
            "a2": [["g1"], ["g2"]],
            "a3": [["g4"], ["g3"]],
            "a4": [["g3"], ["g4"]],
        }
        pairs = matching.build_schedule(groups, attendants, group_tiers, attendant_tiers, feasible_all)
        self.assertEqual(len(pairs), 4)
        self.assert_stable(pairs, groups, attendants, group_tiers, attendant_tiers, feasible_all)
        mapping = dict(pairs)
        # g2-a1 and g4-a3 are the mutually first-choice pairs; the engine keeps both.
        self.assertEqual((mapping["g2"], mapping["g4"]), ("a1", "a3"))
        mutual_first = sum(
            1 for group, attendant in pairs
            if attendant in group_tiers[group][0] and group in attendant_tiers[attendant][0]
        )
        self.assertEqual(mutual_first, 2)

    def test_first_choice_tiebreak_survives_partial_prefix_pruning(self):
        # Regression: a lexicographic prefix prune must not discard the stable
        # matching that carries more mutual first choices on a sparse graph.
        groups = ["g0", "g1", "g2", "g3"]
        attendants = ["a0", "a1", "a2", "a3"]
        group_tiers = {
            "g0": [["a2", "a1"], ["a0"], ["a3"]],
            "g1": [["a0", "a1", "a2"], ["a3"]],
            "g2": [["a0"], ["a3"], ["a2"], ["a1"]],
            "g3": [["a1", "a0", "a2", "a3"]],
        }
        attendant_tiers = {
            "a0": [["g0"], ["g1", "g2", "g3"]],
            "a1": [["g0"], ["g1", "g3"], ["g2"]],
            "a2": [["g3", "g1"], ["g2"], ["g0"]],
            "a3": [["g2", "g3"], ["g0"], ["g1"]],
        }
        edges = {("g0", "a3"), ("g1", "a0"), ("g1", "a3"),
                 ("g2", "a1"), ("g3", "a0"), ("g3", "a3")}
        pairs = matching.build_schedule(groups, attendants, group_tiers, attendant_tiers,
                                        lambda group, attendant: (group, attendant) in edges)
        mapping = dict(pairs)
        self.assertEqual(mapping, {"g1": "a0", "g2": "a1", "g3": "a3"})
        self.assert_stable(pairs, groups, attendants, group_tiers, attendant_tiers,
                           lambda group, attendant: (group, attendant) in edges)


if __name__ == "__main__":
    unittest.main()
