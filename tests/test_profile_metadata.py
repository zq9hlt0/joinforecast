"""Manual profiles and installed version evidence identify the real inputs."""

import subprocess
import sys
import unittest
from importlib.metadata import version

from joinforecast import InputError, Profile, __version__, forecast


class ProfileMetadataTests(unittest.TestCase):
    def test_column_string_is_not_split_into_a_fake_composite_key(self):
        invalid = Profile({("x", "y"): 70}, 70, 0, "ab")
        valid = Profile({("x", "y"): 70}, 70, 0, ("a", "b"))
        for left, right in ((invalid, valid), (valid, invalid)):
            with self.subTest(left=left, right=right), self.assertRaises(InputError):
                forecast(left, right)

    def test_bad_column_name_or_mapping_has_public_error_type(self):
        valid = Profile({("x",): 7}, 7, 0, ("id",))
        for invalid in (
            Profile({("x",): 7}, 7, 0, [["id"]]),
            Profile({("x",): 7}, 7, 0, {"id": 1}),
            Profile([(("x",), 7)], 7, 0, ("id",)),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(InputError):
                forecast(valid, invalid)

    def test_valid_lists_and_tuples_keep_exact_column_names(self):
        left = Profile({("x", "y"): 2}, 2, 0, ["left 1", "left 2"])
        right = Profile({("x", "y"): 3}, 3, 0, ("right 1", "right 2"))
        result = forecast(left, right)
        self.assertEqual(result["left_key_columns"], ["left 1", "left 2"])
        self.assertEqual(result["right_key_columns"], ["right 1", "right 2"])
        self.assertEqual(result["predicted_rows"]["inner"], 6)

    def test_module_cli_and_installed_distribution_report_one_version(self):
        installed = version("joinforecast")
        result = subprocess.run(
            [sys.executable, "-m", "joinforecast", "--version"],
            capture_output=True,
            check=True,
            text=True,
        )
        self.assertEqual((__version__, result.stdout.strip()), (installed, installed))
