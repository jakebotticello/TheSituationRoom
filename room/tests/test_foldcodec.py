"""G31 slice 1: the fold-state codec and its digest (room/foldcodec.py).

    python -m unittest room.tests.test_foldcodec
"""
import array
import collections
import unittest

from room import foldcodec


class Codec(unittest.TestCase):
    def test_every_type_a_fold_holds_comes_back_as_the_same_type(self):
        state = {"by_chair": {"c1": {("inbox", 1): {"room:1", "room:2"}}}, "handed": {("c1", "m"): [(1, "inbox", ("o",))]},
                 "seen": collections.OrderedDict([(("c1", "k2"), True), (("c1", "k1"), True)]),
                 "n": 3, "f": 1.5, "t": True, "none": None, "s": "x", "pairs": {("c1", "t1"), ("c2", "t9")}}
        got = foldcodec.load(foldcodec.dump(state))
        self.assertEqual(got, state)
        self.assertIsInstance(got["seen"], collections.OrderedDict)
        self.assertEqual(list(got["seen"]), [("c1", "k2"), ("c1", "k1")])          # an OrderedDict's order is state
        self.assertIsInstance(got["pairs"], set)
        self.assertIsInstance(next(iter(got["pairs"])), tuple)
        self.assertIs(got["t"], True)

    def test_a_frozenset_loads_as_a_set_with_the_same_digest(self):
        self.assertEqual(foldcodec.digest(foldcodec.load(foldcodec.dump({"a": frozenset({1, 2})}))), foldcodec.digest({"a": {1, 2}}))

    def test_a_signed_q_array_comes_back_and_another_typecode_is_refused(self):
        state = {"ids": (array.array("q", [-2 ** 63, 0, 2 ** 63 - 1]), {"m1"}), "none": array.array("q")}
        got = foldcodec.load(foldcodec.dump(state))
        self.assertEqual(got, state)
        self.assertEqual(got["ids"][0].typecode, "q")
        self.assertEqual(foldcodec.digest(got), foldcodec.digest(state))
        self.assertNotEqual(foldcodec.digest({"a": array.array("q", [1])}), foldcodec.digest({"a": array.array("q", [2])}))
        with self.assertRaises(foldcodec.CodecError):
            foldcodec.dump({"a": array.array("i", [1])})

    def test_a_type_it_cannot_hold_raises_by_name_and_place(self):
        with self.assertRaises(foldcodec.CodecError) as e:
            foldcodec.dump({"outer": {"k": object()}})
        self.assertIn("object", str(e.exception))
        self.assertIn("'k'", str(e.exception))

    def test_a_blob_that_is_not_its_own_is_refused(self):
        for text in ("{", '{"$x": []}', '{"$d": [], "$s": []}'):
            with self.subTest(text=text), self.assertRaises(foldcodec.CodecError):
                foldcodec.load(text)


class Digest(unittest.TestCase):
    def test_a_plain_dict_and_a_set_have_no_order(self):
        self.assertEqual(foldcodec.digest({"a": {"x": 1, "y": 2}, "s": {3, 1, 2}}), foldcodec.digest({"s": {1, 2, 3}, "a": {"y": 2, "x": 1}}))

    def test_an_ordered_dict_and_a_list_do_(self):
        a, b = collections.OrderedDict([("x", 1), ("y", 2)]), collections.OrderedDict([("y", 2), ("x", 1)])
        self.assertNotEqual(foldcodec.digest({"o": a}), foldcodec.digest({"o": b}))
        self.assertNotEqual(foldcodec.digest({"l": [1, 2]}), foldcodec.digest({"l": [2, 1]}))

    def test_one_different_value_moves_it(self):
        self.assertNotEqual(foldcodec.digest({"a": {"c": {"room:1"}}}), foldcodec.digest({"a": {"c": {"room:2"}}}))

    def test_stable_and_hex(self):
        d = foldcodec.digest({"a": 1})
        self.assertEqual(d, foldcodec.digest({"a": 1}))
        self.assertRegex(d, r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
