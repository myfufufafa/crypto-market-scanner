"""Offline unit tests for the SSRF-hardened fetcher (v0.2.0).

All tests are offline: DNS is mocked, no real network access.
Run:  python -m unittest discover -s tests -v
"""

import socket
import unittest
from unittest.mock import Mock, patch

from crypto_market_scanner.secure_fetch import (
    ALLOWED_HOSTS,
    _NoRedirectHandler,
    build_opener,
    host_of,
    validate_fetch_url,
)


def _addrinfo(ip):
    """Fake getaddrinfo result resolving a hostname to one IP."""
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))]


class TestHostOf(unittest.TestCase):
    def test_lowercase_and_trailing_dot(self):
        self.assertEqual(host_of("https://API.CoinGecko.com./x"), "api.coingecko.com")

    def test_no_hostname_returns_none(self):
        self.assertIsNone(host_of("https:///x"))
        self.assertIsNone(host_of("not a url"))


class TestValidateFetchUrl(unittest.TestCase):
    def test_allowlisted_host_public_ip_passes(self):
        with patch("crypto_market_scanner.secure_fetch.socket.getaddrinfo",
                   return_value=_addrinfo("8.8.8.8")):
            self.assertIsNone(
                validate_fetch_url("https://api.coingecko.com/api/v3/ping"))

    def test_all_allowlisted_hosts_pass(self):
        for host in sorted(ALLOWED_HOSTS):
            with patch("crypto_market_scanner.secure_fetch.socket.getaddrinfo",
                       return_value=_addrinfo("1.1.1.1")):
                self.assertIsNone(validate_fetch_url(f"https://{host}/x"),
                                  msg=host)

    def test_unknown_host_rejected(self):
        self.assertEqual(
            validate_fetch_url("https://evil.example.com/x"),
            "host is not allowlisted")

    def test_http_scheme_rejected(self):
        self.assertEqual(
            validate_fetch_url("http://api.coingecko.com/x"),
            "scheme must be https")

    def test_credentials_in_url_rejected(self):
        self.assertEqual(
            validate_fetch_url("https://user:pass@api.coingecko.com/x"),
            "credentials in URL are not allowed")

    def test_no_hostname_rejected(self):
        self.assertEqual(validate_fetch_url("https:///x"), "no hostname")

    def test_encoded_ip_decimal_rejected(self):
        # 2130706433 == 127.0.0.1 in decimal.
        self.assertEqual(
            validate_fetch_url("https://2130706433/x"),
            "hostname looks like an encoded IP address")

    def test_encoded_ip_hex_rejected(self):
        self.assertEqual(
            validate_fetch_url("https://0x7f000001/x"),
            "hostname looks like an encoded IP address")

    def test_encoded_ip_octal_rejected(self):
        self.assertEqual(
            validate_fetch_url("https://0177.0.0.1/x"),
            "hostname looks like an encoded IP address")

    def test_encoded_ip_short_form_rejected(self):
        self.assertEqual(
            validate_fetch_url("https://127.1/x"),
            "hostname looks like an encoded IP address")

    def test_ip_literal_localhost_rejected(self):
        self.assertEqual(
            validate_fetch_url("https://127.0.0.1:8899/x"),
            "IP literal is not allowlisted")

    def test_ip_literal_public_but_not_allowlisted_rejected(self):
        self.assertEqual(
            validate_fetch_url("https://8.8.8.8/x"),
            "IP literal is not allowlisted")

    def test_dns_resolves_to_private_ip_rejected(self):
        with patch("crypto_market_scanner.secure_fetch.socket.getaddrinfo",
                   return_value=_addrinfo("10.0.0.5")):
            self.assertEqual(
                validate_fetch_url("https://api.coingecko.com/x"),
                "hostname resolves to a non-public IP")

    def test_dns_resolves_to_metadata_ip_rejected(self):
        with patch("crypto_market_scanner.secure_fetch.socket.getaddrinfo",
                   return_value=_addrinfo("169.254.169.254")):
            self.assertEqual(
                validate_fetch_url("https://api.coingecko.com/x"),
                "hostname resolves to a non-public IP")

    def test_dns_failure_fails_closed(self):
        with patch("crypto_market_scanner.secure_fetch.socket.getaddrinfo",
                   side_effect=socket.gaierror("no such host")):
            self.assertEqual(
                validate_fetch_url("https://api.coingecko.com/x"),
                "hostname does not resolve")

    def test_benchmarking_range_exception_passes(self):
        # 198.18.0.0/15: the VM egress proxy resolves public hosts here.
        with patch("crypto_market_scanner.secure_fetch.socket.getaddrinfo",
                   return_value=_addrinfo("198.18.216.84")):
            self.assertIsNone(
                validate_fetch_url("https://api.coingecko.com/x"))


class TestNoRedirect(unittest.TestCase):
    def test_redirect_handler_refuses(self):
        handler = _NoRedirectHandler()
        self.assertIsNone(
            handler.redirect_request(Mock(), Mock(), 302, "Found", {}, "https://evil.example.com/"))

    def test_opener_is_redirect_free(self):
        opener = build_opener()
        handlers = [type(h).__name__ for h in opener.handlers]
        self.assertIn("_NoRedirectHandler", handlers)


class TestFetchWiring(unittest.TestCase):
    def test_http_json_refuses_disallowed_url_without_network(self):
        """A disallowed URL must fail before any socket is opened."""
        from crypto_market_scanner.errors import FetchRefused
        from crypto_market_scanner.fetch import http_json

        with patch("urllib.request.OpenerDirector.open",
                   side_effect=AssertionError("network touched")):
            with self.assertRaises(FetchRefused):
                http_json("https://evil.example.com/x")

    def test_curl_json_refuses_disallowed_url_without_subprocess(self):
        from crypto_market_scanner.errors import FetchRefused
        from crypto_market_scanner.fetch import curl_json

        with patch("crypto_market_scanner.fetch.subprocess.run",
                   side_effect=AssertionError("subprocess touched")):
            with self.assertRaises(FetchRefused):
                curl_json("https://evil.example.com/info", {"type": "x"})

    def test_curl_json_passes_no_redirect_flag(self):
        """curl must be invoked with --max-redirs 0 (and -f)."""
        from crypto_market_scanner.fetch import curl_json

        fake = Mock()
        fake.returncode = 0
        fake.stdout = '{"ok": true}'
        fake.stderr = ""
        with patch("crypto_market_scanner.secure_fetch.socket.getaddrinfo",
                   return_value=_addrinfo("8.8.8.8")), \
             patch("crypto_market_scanner.fetch.subprocess.run",
                   return_value=fake) as run:
            self.assertEqual(curl_json("https://api.hyperliquid.xyz/info",
                                       {"type": "x"}), {"ok": True})
            cmd = run.call_args.args[0]
            self.assertIn("--max-redirs", cmd)
            self.assertIn("0", cmd)
            self.assertIn("-f", cmd)


if __name__ == "__main__":
    unittest.main()
