"""P9 read-only unit tests for Cboe final redirect endpoint validation (no network)."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from fcews.collect import fetch_cboe_vix

NOW = datetime(2026, 10, 29, 1, 0, tzinfo=timezone.utc)
BODY = "DATE,OPEN,HIGH,LOW,CLOSE\n10/28/2026,99,101,98,18.5\n"
VALID_PATH = "/api/global/us_indices/daily_prices/VIX_History.csv"


class FakeResponse:
    def __init__(self, body: str, final_url: str):
        self._body = body.encode("utf-8")
        self._final_url = final_url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            return self._body
        return self._body[:n]

    def geturl(self) -> str:
        return self._final_url


class CboeFinalEndpointP9Tests(unittest.TestCase):
    def test_valid_default_port_and_explicit_443_are_accepted(self) -> None:
        for final_url in (
            "https://cdn-api.cboe.com" + VALID_PATH,
            "https://cdn-api.cboe.com:443" + VALID_PATH,
        ):
            with self.subTest(final_url=final_url):
                with patch("fcews.collect.urlopen", lambda request, timeout=8.0, u=final_url: FakeResponse(BODY, u)):
                    obs = fetch_cboe_vix(0.1, NOW)
                self.assertEqual((obs.date, obs.value), ("2026-10-28", 18.5))

    def test_nonstandard_port_userinfo_control_empty_port_and_wrong_path_are_rejected(self) -> None:
        bad_urls = [
            "https://cdn-api.cboe.com:8443" + VALID_PATH,
            "https://user@cdn-api.cboe.com" + VALID_PATH,
            "https://cdn-api.cboe.com:" + VALID_PATH,
            "https://cdn-api.cboe.com\n" + VALID_PATH,
            "https://cdn-api.cboe.com\r" + VALID_PATH,
            "https://cdn-api.cboe.com" + VALID_PATH + "?download=1",
            "https://cdn-api.cboe.com/api/global/us_indices/daily_prices/OTHER.csv",
            "https://evil.example" + VALID_PATH,
        ]
        for final_url in bad_urls:
            with self.subTest(final_url=final_url):
                def fake_urlopen(request, timeout=8.0, u=final_url):
                    return FakeResponse(BODY, u)
                with patch("fcews.collect.urlopen", fake_urlopen):
                    with self.assertRaisesRegex(ValueError, "unexpected final redirect URL"):
                        fetch_cboe_vix(0.1, NOW)


if __name__ == "__main__":
    unittest.main()