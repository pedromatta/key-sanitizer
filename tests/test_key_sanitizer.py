import argparse
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import key_sanitizer as ks  # noqa: E402  (works without evdev installed)


class KeyNameTests(unittest.TestCase):
    def test_accepts_valid(self):
        for v in ("space", "a", "F13", "ctrl+shift+x", "KP_Enter"):
            self.assertEqual(ks.key_name(v), v)

    def test_rejects_invalid(self):
        for v in ("", "-rf", "a b", "a;b", "$(x)", "a\nb", "'a'"):
            with self.assertRaises(argparse.ArgumentTypeError):
                ks.key_name(v)


class DebouncerTests(unittest.TestCase):
    def test_zero_interval_allows_all(self):
        d = ks.Debouncer(0, clock=lambda: 0.0)
        self.assertTrue(d.allow() and d.allow())

    def test_rate_limits(self):
        t = [0.0]
        d = ks.Debouncer(50, clock=lambda: t[0])
        self.assertTrue(d.allow())
        t[0] = 0.02
        self.assertFalse(d.allow())
        t[0] = 0.06
        self.assertTrue(d.allow())


class ParserTests(unittest.TestCase):
    def test_defaults(self):
        a = ks.build_parser().parse_args([])
        self.assertEqual((a.window, a.key, a.debounce, a.dry_run), ("Typing", "space", 0.0, False))


if __name__ == "__main__":
    unittest.main()
