"""Tests for garmin_transport.py: every start checks every function of the library, and only an unchanged function's
source is not read again. A stand-in for garminconnect; the check on the real one is in test_garmin_library.py.

    cd ext && python3 -m unittest discover -s tests -t tests -p test_garmin_transport.py
"""

from __future__ import annotations

import gc
import inspect
import sys
import types
import unittest
import weakref
from unittest import mock

import garmin_transport


def good(self, path):
    return self.client.request("GET", "connect", path)


def also_good(self, path):
    return self.connectapi(path)


def bypass(self, path):
    return self._api_session.request("GET", path)


def shipped(function):
    """A copy of FUNCTION, as if the library's own module defined it (a new object each time)."""
    copy = types.FunctionType(function.__code__, function.__globals__, function.__name__)
    copy.__module__ = "garminconnect.client"
    copy.__qualname__ = function.__name__
    return copy


class EveryStart(unittest.TestCase):
    def setUp(self):
        package = types.ModuleType("garminconnect")
        self.module = types.ModuleType("garminconnect.client")
        package.client = self.module
        patcher = mock.patch.dict(sys.modules, {"garminconnect": package, "garminconnect.client": self.module})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.module.good = shipped(good)
        self.module.also_good = shipped(also_good)
        self.sources = mock.patch.object(garmin_transport.inspect, "getsource", side_effect=inspect.getsource)
        self.read = self.sources.start()
        self.addCleanup(self.sources.stop)

    def refused(self):
        with self.assertRaises(RuntimeError) as cm:
            garmin_transport.check_no_other_transport()
        self.assertIn("uses self._api_session.request", str(cm.exception))

    def test_an_unchanged_function_is_read_once(self):
        garmin_transport.check_no_other_transport()
        self.assertEqual(self.read.call_count, 2)
        garmin_transport.check_no_other_transport()
        self.assertEqual(self.read.call_count, 2)

    def test_a_function_that_sends_by_itself_fails_every_check(self):
        self.module.stream = shipped(bypass)
        for _ in range(3):
            self.refused()

    def test_a_new_or_replaced_function_is_read_after_a_good_check(self):
        garmin_transport.check_no_other_transport()
        with mock.patch.object(self.module, "stream", shipped(bypass), create=True):
            self.refused()
        garmin_transport.check_no_other_transport()
        with mock.patch.object(self.module, "good", shipped(bypass)):
            self.refused()
        garmin_transport.check_no_other_transport()

    def test_a_function_changed_in_place_is_read_again(self):
        garmin_transport.check_no_other_transport()
        self.module.good.__code__ = bypass.__code__
        self.refused()
        self.module.good.__code__ = good.__code__
        garmin_transport.check_no_other_transport()

    def test_a_source_that_cannot_be_read_fails_every_check(self):
        self.read.side_effect = OSError("could not get source code")
        for _ in range(2):
            with self.assertRaises(OSError):
                garmin_transport.check_no_other_transport()

    def test_a_function_that_is_gone_is_not_kept(self):
        function = shipped(good)
        self.assertEqual(garmin_transport._session_uses(function), [])
        gone = weakref.ref(function)
        self.read.reset_mock()  # the mock keeps the arguments of its calls
        del function
        gc.collect()
        self.assertIsNone(gone())


if __name__ == "__main__":
    unittest.main()
