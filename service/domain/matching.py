"""Stable bipartite matching with tiered preferences for shift handoffs.

Both sides submit ordered preference lists where entries at the same tier are
tied.  A pair is viable only when both sides name each other and the handoff is
feasible at the group's counter.  A schedule is unusable when another group and
attendant would both be strictly better off swapping away from it, so the result
is stable in the weak sense.

Among all stable schedules the engine keeps a maximum-cardinality one, then the
largest combined number of first-choice pairings, with the lexicographically
smallest pair set as the final deterministic tie-break.  A branch-and-bound
search prunes on cardinality and first-choice upper bounds and stops early once
a perfect matching of mutual first choices is found.
"""

MAX_SIDE = 8


def _rank(tiers):
    return {member: index for index, tier in enumerate(tiers) for member in tier}


def build_schedule(groups, attendants, group_tiers, attendant_tiers, feasible):
    """Return the chosen matching as a sorted list of ``(group, attendant)`` pairs."""
    if len(groups) > MAX_SIDE or len(attendants) > MAX_SIDE:
        raise ValueError(f"A shift covers at most {MAX_SIDE} groups and attendants")
    group_ranks = {group: _rank(group_tiers.get(group, ())) for group in groups}
    attendant_ranks = {attendant: _rank(attendant_tiers.get(attendant, ()))
                       for attendant in attendants}
    options = {}
    for group in groups:
        options[group] = sorted(
            (attendant for attendant in attendants
             if attendant in group_ranks[group]
             and group in attendant_ranks[attendant]
             and feasible(group, attendant)),
            key=lambda attendant: (group_ranks[group][attendant], attendant),
        )

    def mutual(group, attendant):
        return (attendant in group_ranks[group]
                and group in attendant_ranks[attendant]
                and feasible(group, attendant))

    def blocks(group, attendant, match_of_group, match_of_attendant):
        """A final blocking pair: both members already assigned elsewhere."""
        if not mutual(group, attendant):
            return False
        current_group, current_attendant = match_of_group[group], match_of_attendant[attendant]
        if current_group is None or current_attendant is None:
            return False
        return (group_ranks[group][attendant] < group_ranks[group][current_group]
                and attendant_ranks[attendant][group]
                < attendant_ranks[attendant][current_attendant])

    def creates_block(group, attendant, match_of_group, match_of_attendant):
        for other_group in groups:
            other_attendant = match_of_group[other_group]
            if other_attendant is not None and blocks(other_group, attendant,
                                                       match_of_group, match_of_attendant):
                return True
        for other_attendant in attendants:
            other_group = match_of_attendant[other_attendant]
            if other_group is not None and blocks(group, other_attendant,
                                                   match_of_group, match_of_attendant):
                return True
        return False

    def leaf_is_stable(match_of_group, match_of_attendant):
        """Check blocking pairs that involve an unmatched party."""
        for group in groups:
            group_match = match_of_group[group]
            for attendant in attendants:
                if not mutual(group, attendant):
                    continue
                attendant_match = match_of_attendant[attendant]
                if group_match is not None and attendant_match is not None:
                    continue
                if group_match is None and attendant_match is None:
                    return False
                if group_match is None:
                    if attendant_ranks[attendant][group] < attendant_ranks[attendant][attendant_match]:
                        return False
                elif group_ranks[group][attendant] < group_ranks[group][group_match]:
                    return False
        return True

    order = sorted(groups, key=lambda group: (len(options[group]), group))
    match_of_group = dict.fromkeys(groups)
    match_of_attendant = dict.fromkeys(attendants)
    best = {"card": -1, "first_sum": -1, "group_first": -1, "attendant_first": -1,
            "key": None, "match": None}
    g_first = 0
    a_first = 0

    def score(mapping):
        card = sum(match is not None for match in mapping.values())
        gf = sum(1 for group, attendant in mapping.items()
                 if attendant is not None and group_ranks[group][attendant] == 0)
        af = sum(1 for group, attendant in mapping.items()
                 if attendant is not None and attendant_ranks[attendant][group] == 0)
        return card, gf + af, gf, af

    def consider():
        if not leaf_is_stable(match_of_group, match_of_attendant):
            return
        card, first_sum, gf, af = score(match_of_group)
        key = tuple(sorted((group, attendant)
                           for group, attendant in match_of_group.items()
                           if attendant is not None))
        candidate = (card, first_sum, gf, af)
        current = (best["card"], best["first_sum"], best["group_first"], best["attendant_first"])
        if candidate > current or (candidate == current
                                   and (best["key"] is None or key < best["key"])):
            best.update(card=card, first_sum=first_sum, group_first=gf,
                        attendant_first=af, key=key, match=dict(match_of_group))

    def greedy_seed():
        """A deterministic feasible matching supplies strong initial bounds."""
        seed_g, seed_a = dict.fromkeys(groups), dict.fromkeys(attendants)
        for group in order:
            for attendant in options[group]:
                if seed_a[attendant] is not None:
                    continue
                seed_g[group] = attendant
                seed_a[attendant] = group
                if creates_block(group, attendant, seed_g, seed_a):
                    seed_g[group], seed_a[attendant] = None, None
                    continue
                break
        if leaf_is_stable(seed_g, seed_a):
            card, first_sum, gf, af = score(seed_g)
            key = tuple(sorted((group, attendant)
                               for group, attendant in seed_g.items() if attendant is not None))
            best.update(card=card, first_sum=first_sum, group_first=gf,
                        attendant_first=af, key=key, match=dict(seed_g))

    def bounds(position, card):
        remaining = order[position:]
        ub_card = card
        ub_gf, ub_af = g_first, a_first
        for group in remaining:
            available = [attendant for attendant in options[group]
                         if match_of_attendant[attendant] is None]
            if available:
                ub_card += 1
                if any(group_ranks[group][attendant] == 0 for attendant in available):
                    ub_gf += 1
        for attendant in attendants:
            if match_of_attendant[attendant] is None and any(
                    mutual(group, attendant) and match_of_group[group] is None
                    and attendant_ranks[attendant][group] == 0
                    for group in remaining):
                ub_af += 1
        return ub_card, ub_gf, ub_af

    maximum_cardinality = min(len(groups), len(attendants))

    def reached_theoretical_maximum():
        """A perfect matching of mutual first choices cannot be improved on."""
        return (best["card"] == maximum_cardinality
                and best["group_first"] == maximum_cardinality
                and best["attendant_first"] == maximum_cardinality)

    def search(position, card):
        nonlocal g_first, a_first
        if reached_theoretical_maximum():
            return
        if position == len(order):
            consider()
            return
        ub_card, ub_gf, ub_af = bounds(position, card)
        if ub_card < best["card"]:
            return
        if ub_card == best["card"] and ub_gf + ub_af < best["first_sum"]:
            return
        group = order[position]
        for attendant in options[group]:
            if match_of_attendant[attendant] is not None:
                continue
            match_of_group[group] = attendant
            match_of_attendant[attendant] = group
            if not creates_block(group, attendant, match_of_group, match_of_attendant):
                gained_g = group_ranks[group][attendant] == 0
                gained_a = attendant_ranks[attendant][group] == 0
                if gained_g:
                    g_first += 1
                if gained_a:
                    a_first += 1
                search(position + 1, card + 1)
                if gained_g:
                    g_first -= 1
                if gained_a:
                    a_first -= 1
            match_of_group[group] = None
            match_of_attendant[attendant] = None
        search(position + 1, card)

    greedy_seed()
    if not reached_theoretical_maximum():
        search(0, 0)
    if best["match"] is None:
        return []
    return sorted((group, attendant) for group, attendant in best["match"].items()
                  if attendant is not None)
