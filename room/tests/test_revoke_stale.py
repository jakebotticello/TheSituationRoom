"""oc#200: a retired seat whose credential outlived its chair read "a credential of it is live" and could never be removed.
Occupancy.revoke_stale revokes a credential no occupant, spawn or open stop holds, and never one that is held. Over
test_cutover's rig: a real Occupancy and credential store, and x1 seated at generation 1.

    python -m unittest room.tests.test_revoke_stale
"""
from room.tests import test_cutover


class RevokeStale(test_cutover.Rig):
    def test_a_credential_nobody_holds_is_revoked_and_named_in_the_log(self):
        self.chairs.mint("ghost", 4)
        self.chairs.mint("ghost", 5)
        self.assertEqual(self.occ.vacancy("ghost"), ["a credential of it is live"])
        self.assertEqual(self.occ.revoke_stale("ghost"), [4, 5])
        self.assertEqual((self.chairs.generations("ghost"), self.occ.vacancy("ghost")), (set(), []))
        self.assertEqual(self.events("occupant_credential_revoked")[-1]["meta"]["generations"], [4, 5])
        self.assertEqual(self.occ.revoke_stale("ghost"), [], "a second pass finds nothing and logs nothing more")
        self.assertEqual(len(self.events("occupant_credential_revoked")), 1)

    def test_a_key_that_parses_as_generation_zero_is_revoked_too(self):
        """cxs, oc#200: `c.g0` counts as a live generation 1 but `revoke(c, 1)` only moves `c.g1` and the bare `c`."""
        self.chairs.mint("ghost", 0)
        self.assertEqual(self.occ.vacancy("ghost"), ["a credential of it is live"])
        self.assertEqual(self.occ.revoke_stale("ghost"), [1])
        self.assertEqual((self.chairs.generations("ghost"), self.occ.vacancy("ghost")), (set(), []))

    def test_a_seated_chairs_credential_is_never_revoked(self):
        self.assertEqual(self.chairs.generations("x1"), {1})
        self.assertEqual(self.occ.revoke_stale("x1"), [])
        self.assertEqual(self.chairs.generations("x1"), {1})
        self.assertEqual(self.events("occupant_credential_revoked"), [])
