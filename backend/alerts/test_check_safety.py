"""Website and certificate checks must not reach private or reserved addresses (SSRF)."""

import socket
from unittest import mock

import pytest

from alerts import services


def addrinfo(*addresses):
    out = []
    for address in addresses:
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        sockaddr = (address, 443, 0, 0) if family == socket.AF_INET6 else (address, 443)
        out.append((family, socket.SOCK_STREAM, 6, "", sockaddr))
    return out


@pytest.mark.parametrize(
    "addresses",
    [
        ["127.0.0.1"],
        ["10.0.0.5"],
        ["192.168.1.10"],
        ["172.17.0.2"],
        ["169.254.169.254"],
        ["0.0.0.0"],
        ["::1"],
        ["fd00::1"],
        ["::ffff:127.0.0.1"],
        ["93.184.216.34", "10.0.0.5"],
    ],
)
def test_private_or_mixed_addresses_are_refused_without_connecting(addresses):
    with (
        mock.patch("alerts.services.socket.getaddrinfo", return_value=addrinfo(*addresses)),
        mock.patch("alerts.services.socket.create_connection") as connect,
    ):
        assert services.check_http("internal.example.com") == (
            "refused: the domain points to a private or reserved address"
        )
        assert services.get_certificate_expiry("internal.example.com") is None
    connect.assert_not_called()


def test_public_address_is_connected_to_by_ip_with_the_name_for_tls():
    with (
        mock.patch("alerts.services.socket.getaddrinfo", return_value=addrinfo("93.184.216.34")),
        mock.patch("alerts.services.socket.create_connection", side_effect=OSError("down")) as connect,
    ):
        assert services.check_http("shop.example.com") == "connection failed (OSError)"
    # The checked address is used, so the name can't resolve elsewhere in between.
    assert connect.call_args.args[0] == ("93.184.216.34", 443)


def test_unresolvable_name_is_a_connection_failure():
    with mock.patch("alerts.services.socket.getaddrinfo", side_effect=socket.gaierror("no such host")):
        assert services.check_http("nope.invalid") == "connection failed (OSError)"


def test_private_checks_can_be_allowed_for_internal_installs(settings):
    settings.SITEOPS_ALLOW_PRIVATE_CHECKS = True
    with (
        mock.patch("alerts.services.socket.getaddrinfo", return_value=addrinfo("10.0.0.5")),
        mock.patch("alerts.services.socket.create_connection", side_effect=OSError("down")) as connect,
    ):
        services.check_http("intranet.local")
    assert connect.call_args.args[0] == ("10.0.0.5", 443)


class FakeTLS:
    def __init__(self, status_line: bytes):
        self.status_line = status_line
        self.sent = b""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def settimeout(self, _timeout):
        pass

    def sendall(self, data):
        self.sent += data

    def makefile(self, _mode):
        import io

        return io.BytesIO(self.status_line + b"\r\n")


@pytest.mark.parametrize(
    "status_line,expected",
    [
        (b"HTTP/1.1 200 OK", None),
        (b"HTTP/1.1 301 Moved Permanently", None),
        (b"HTTP/1.1 403 Forbidden", None),
        (b"HTTP/1.1 502 Bad Gateway", "HTTP 502"),
        (b"garbage", "invalid HTTP response"),
    ],
)
def test_status_codes_and_redirects_not_followed(status_line, expected):
    tls = FakeTLS(status_line)
    with mock.patch("alerts.services._tls_connection", return_value=tls):
        assert services.check_http("shop.example.com") == expected
    assert tls.sent.startswith(b"GET / HTTP/1.1\r\nHost: shop.example.com\r\n")
