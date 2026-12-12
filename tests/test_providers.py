# SPDX-License-Identifier: GPL-2.0-only
import unittest

from shiplab import providers
from tests.fakeprovider import FakeProvider


class ProvidersTest(unittest.TestCase):
    def test_the_real_providers_are_https(self):
        for url in providers.BASE_URLS.values():
            self.assertTrue(url.startswith("https://"), url)

    def test_plain_http_only_to_this_machine(self):
        saved = dict(providers.BASE_URLS)
        try:
            providers.BASE_URLS["pixellab"] = "http://example.com"
            with self.assertRaises(providers.ProviderError):
                providers.request("pixellab", "GET", "/x", "k")
        finally:
            providers.BASE_URLS.update(saved)

    def test_an_error_answer_hides_its_body_and_the_key(self):
        with FakeProvider({"detail": "key sk-123 is out of credits"}, status=402):
            with self.assertRaises(providers.ProviderError) as caught:
                providers.request("pixellab", "POST", "/v2/x", "sk-123", {})
        self.assertEqual(caught.exception.status, 402)
        self.assertNotIn("sk-123", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)

    def test_an_unknown_provider(self):
        with self.assertRaises(providers.ProviderError):
            providers.request("meshy", "GET", "/", "k")
