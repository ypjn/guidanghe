import pathlib
import shutil
import tempfile
import unittest

from 资料库.blocks import LibraryError
from 资料库.client import LibraryClient
from 资料库.endpoint import load_endpoint, save_endpoint
from 资料库.reach import parse_tailscale_ipv4, read_tailscale_ipv4, resolve_listen_host
from 资料库.server import main


class ReachTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.mkdtemp()
        self.tmp = pathlib.Path(self._dir)

    def tearDown(self) -> None:
        shutil.rmtree(self._dir, ignore_errors=True)

    def test_parse_one_tailscale_address(self) -> None:
        self.assertEqual(parse_tailscale_ipv4("100.64.1.8\n"), "100.64.1.8")

    def test_reject_lan_empty_and_two_addresses(self) -> None:
        with self.assertRaises(LibraryError):
            parse_tailscale_ipv4("192.168.1.10\n")
        with self.assertRaises(LibraryError):
            parse_tailscale_ipv4("\n")
        with self.assertRaises(LibraryError):
            parse_tailscale_ipv4("100.64.0.1\n100.64.0.2\n")

    def test_lookup_uses_tailscale_ip_command(self) -> None:
        seen: list[list[str]] = []

        def run(args: list[str]) -> str:
            seen.append(args)
            return "100.99.0.4\n"

        self.assertEqual(read_tailscale_ipv4(run), "100.99.0.4")
        self.assertEqual(seen, [["tailscale", "ip", "-4"]])

        def broken(args: list[str]) -> str:
            raise OSError("missing")

        with self.assertRaises(LibraryError):
            read_tailscale_ipv4(broken)

    def test_tailscale_and_host_are_alternatives(self) -> None:
        def run(args: list[str]) -> str:
            return "100.64.0.9\n"

        self.assertEqual(resolve_listen_host(None, tailscale=True, run=run, environ={}), "100.64.0.9")
        self.assertEqual(resolve_listen_host(None, tailscale=False, environ={}), "127.0.0.1")
        self.assertEqual(resolve_listen_host("192.168.1.20", tailscale=False, environ={}), "192.168.1.20")
        with self.assertRaises(LibraryError):
            resolve_listen_host("192.168.1.20", tailscale=True, run=run, environ={})
        with self.assertRaises(LibraryError):
            resolve_listen_host("0.0.0.0", tailscale=False, environ={})

    def test_failed_tailscale_lookup_does_not_create_the_catalog(self) -> None:
        def run(args: list[str]) -> str:
            raise LibraryError("未登录 Tailscale")

        code = main(["--tailscale", "--data", str(self.tmp)], run=run)
        self.assertEqual(code, 2)
        self.assertFalse((self.tmp / "catalog.sqlite").exists())

        def unused(args: list[str]) -> str:
            raise AssertionError("不应查询 Tailscale")

        code = main(["--tailscale", "--host", "127.0.0.1", "--data", str(self.tmp)], run=unused)
        self.assertEqual(code, 2)
        self.assertFalse((self.tmp / "catalog.sqlite").exists())

    def test_endpoint_round_trip(self) -> None:
        path = self.tmp / "endpoint.json"
        saved = save_endpoint(str(path), "http://guidanghe-library:8787/")
        self.assertEqual(saved, "http://guidanghe-library:8787")
        self.assertEqual(load_endpoint(str(path)), "http://guidanghe-library:8787")
        client = LibraryClient.from_endpoint(str(path), "device")
        self.assertEqual(client.base, "http://guidanghe-library:8787")
        self.assertFalse(client.probe())
        with self.assertRaises(LibraryError):
            save_endpoint(str(self.tmp / "bad.json"), "https://127.0.0.1:8787")
        with self.assertRaises(LibraryError):
            load_endpoint(str(self.tmp / "missing.json"))
