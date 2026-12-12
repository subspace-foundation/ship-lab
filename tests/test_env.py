# SPDX-License-Identifier: GPL-2.0-only
import unittest

from shiplab.env import scrubbed_env


class ScrubbedEnvTest(unittest.TestCase):
    def test_drops_every_shiplab_key(self):
        env = {
            "SHIPLAB_PIXELLAB_KEY": "a",
            "SHIPLAB_TRIPO_KEY": "b",
            "SHIPLAB_SOME_FUTURE_KEY": "c",
            "SHIPLAB_DAILY_CAP_USD": "3",
            "PATH": "/usr/bin",
            "HOME": "/home/worker",
        }
        out = scrubbed_env(env)
        self.assertEqual(out, {"SHIPLAB_DAILY_CAP_USD": "3", "PATH": "/usr/bin", "HOME": "/home/worker"})
        self.assertIn("SHIPLAB_PIXELLAB_KEY", env, "the original is left alone")

    def test_drops_other_secret_names(self):
        env = {"OTHER_API_KEY": "x", "GH_TOKEN": "y", "DB_PASSWORD": "z", "aws_secret": "w", "LANG": "C"}
        self.assertEqual(scrubbed_env(env), {"LANG": "C"})

    def test_defaults_to_this_process(self):
        import os

        os.environ["SHIPLAB_TEST_ONLY_KEY"] = "secret"
        try:
            self.assertNotIn("SHIPLAB_TEST_ONLY_KEY", scrubbed_env())
        finally:
            del os.environ["SHIPLAB_TEST_ONLY_KEY"]
