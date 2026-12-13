"""status_common.failure_place: where an exception was raised, as a log line shows it."""

import unittest

import status_common as sc


class FailurePlace(unittest.TestCase):
    def test_a_file_of_a_package_is_named_with_its_package(self):
        try:
            sc.parse_date("SECRET-VALUE", sc.ZoneInfo("UTC"))
        except sc.BadArgument as e:
            place = sc.failure_place(e)
        self.assertRegex(place, r"^status_common/clock\.py:\d+ \w+$")
        self.assertNotIn("SECRET", place)

    def test_a_file_outside_a_package_is_named_alone(self):
        try:
            raise KeyError("SECRET-VALUE")
        except KeyError as e:
            place = sc.failure_place(e)
        self.assertRegex(place, r"^test_status_common_place\.py:\d+ test_a_file_outside_a_package_is_named_alone$")


if __name__ == "__main__":
    unittest.main()
