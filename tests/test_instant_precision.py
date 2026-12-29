"""Order collection, entitlement and ledger timestamps without rounding a cutoff."""

import unittest

from palamedes_sdk.evidence_modules import _instant


class InstantTests(unittest.TestCase):
    def test_equivalent_fractions_and_offsets_have_one_sort_key(self):
        for forms in (
            ("2026-01-01T00:00:00Z", "2025-12-31T19:00:00-05:00", "2026-01-01 09:00+09",
             "20260101T090000.000000000+0900", "2026-01-01T05:30:00,0+05:30"),
            ("2026-01-01T00:00:00.1Z", "2026-01-01T09:00:00.1000000000+09:00"),
            ("2026-01-01T00:00:00.000000001Z", "2025-12-31T20:30:00.00000000100-0330"),
        ):
            with self.subTest(forms=forms):
                self.assertEqual(len({_instant(stamp) for stamp in forms}), 1)

    def test_subsecond_order_includes_both_sides_of_a_second_boundary(self):
        values = ["2025-12-31T23:59:59.999999999999999Z", "2026-01-01T00:00:00Z"]
        for digits in ("000000000001", "000000001", "000000009", "00000001", "001", "01",
                       "09", "1", "1000000001", "11", "2", "9", "99", "999999999"):
            values.append(f"2026-01-01T00:00:00.{digits}Z")
        values.append("2026-01-01T00:00:01Z")
        for earlier, later in zip(values, values[1:]):
            with self.subTest(earlier=earlier, later=later):
                self.assertLess(_instant(earlier), _instant(later))

    def test_invalid_dates_partial_offsets_and_overflow_are_rejected(self):
        for value in (None, 0, False, "", "2026-01-01", "2026-02-29T00:00:00Z", "2026-01-01T00:60:00Z",
                      "2026-01-01T00:00:00", "2026-01-01T00:00:00+00:60", "2026-01-01T00:00:00-2361",
                      "2026-01-01T00:00:00+24:00", "2026-01-01T00:00:00+05:", "2026-01-01T00:00.1Z",
                      "2026-01-01X00:00:00Z", "2026-01-01T00:00:00.Z", "2026-01-01T00:00:00.123Zextra"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                _instant(value)
