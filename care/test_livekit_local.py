"""Loopback LiveKit allowance: plain ws/http only in DEBUG to loopback."""

import importlib.util
import secrets
import tempfile
from pathlib import Path

from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from care import media

SECRET = secrets.token_urlsafe(48)
BASE = {
    "LIVEKIT_API_KEY": "test-key",
    "LIVEKIT_API_SECRET": SECRET,
    "LIVEKIT_EXPLICIT_ROOMS_CONFIRMED": True,
}


def configured(url, api_url, debug):
    with override_settings(LIVEKIT_URL=url, LIVEKIT_API_URL=api_url, DEBUG=debug, **BASE):
        return media.configured()


class LoopbackAllowanceTests(SimpleTestCase):
    def test_secure_schemes_allowed_anywhere(self):
        for debug in (False, True):
            self.assertTrue(
                configured("wss://media.example.invalid", "https://media.example.invalid", debug)
            )

    def test_plain_loopback_allowed_only_in_debug(self):
        for host in ("127.0.0.1", "localhost", "[::1]"):
            self.assertTrue(configured(f"ws://{host}:7880", f"http://{host}:7880", True), host)
            self.assertFalse(configured(f"ws://{host}:7880", f"http://{host}:7880", False), host)

    def test_plain_non_loopback_rejected_even_in_debug(self):
        for url, api_url in (
            ("ws://media.example.invalid", "http://media.example.invalid"),
            ("ws://192.168.1.10:7880", "http://192.168.1.10:7880"),
            ("ws://127.0.0.1.evil.example", "http://127.0.0.1.evil.example"),
            ("ws://127.0.0.1:7880", "http://media.example.invalid"),
            ("wss://media.example.invalid", "http://127.0.0.1:7880"),
        ):
            # Last case: http loopback API in DEBUG is allowed on its own;
            # the mixed non-loopback plain cases must all be rejected.
            expected = url.startswith("wss://")
            self.assertEqual(configured(url, api_url, True), expected, (url, api_url))
            self.assertFalse(configured(url, api_url, False), (url, api_url))

    def test_credentials_query_and_fragment_still_rejected(self):
        for url in (
            "ws://user:pass@127.0.0.1:7880",
            "ws://127.0.0.1:7880/?token=x",
            "ws://127.0.0.1:7880/#frag",
            "ws://127.0.0.1:notaport",
        ):
            self.assertFalse(configured(url, "http://127.0.0.1:7880", True), url)

    def test_csp_lists_plain_loopback_origins_only_in_debug(self):
        url = reverse("login")
        with override_settings(
            LIVEKIT_URL="ws://127.0.0.1:7880",
            LIVEKIT_API_URL="http://127.0.0.1:7880",
            DEBUG=True,
            **BASE,
        ):
            csp = self.client.get(url)["Content-Security-Policy"]
        self.assertIn("ws://127.0.0.1:7880", csp)
        self.assertIn("http://127.0.0.1:7880", csp)
        with override_settings(
            LIVEKIT_URL="ws://127.0.0.1:7880",
            LIVEKIT_API_URL="http://127.0.0.1:7880",
            DEBUG=False,
            **BASE,
        ):
            csp = self.client.get(url)["Content-Security-Policy"]
        self.assertNotIn("127.0.0.1:7880", csp)
        with override_settings(
            LIVEKIT_URL="ws://media.example.invalid",
            LIVEKIT_API_URL="http://media.example.invalid",
            DEBUG=True,
            **BASE,
        ):
            csp = self.client.get(url)["Content-Security-Policy"]
        self.assertNotIn("media.example.invalid", csp)


def load_setup_module():
    path = Path(__file__).resolve().parent.parent / "scripts" / "setup_local.py"
    spec = importlib.util.spec_from_file_location("setup_local", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SetupLocalLiveKitTests(SimpleTestCase):
    def test_setup_generates_matching_env_and_yaml_idempotently(self):
        setup_local = load_setup_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            setup_local.setup(root)
            env_first = (root / ".env").read_text()
            yaml_first = (root / "livekit.local.yaml").read_text()
            setup_local.setup(root)
            self.assertEqual((root / ".env").read_text(), env_first)
            self.assertEqual((root / "livekit.local.yaml").read_text(), yaml_first)
            values = setup_local._parse_env(env_first)
            self.assertEqual(values["LIVEKIT_URL"], "ws://127.0.0.1:7880")
            self.assertEqual(values["LIVEKIT_API_URL"], "http://127.0.0.1:7880")
            self.assertEqual(values["LIVEKIT_EXPLICIT_ROOMS_CONFIRMED"], "1")
            self.assertGreaterEqual(len(values["LIVEKIT_API_SECRET"]), 32)
            self.assertIn(values["LIVEKIT_API_KEY"], yaml_first)
            self.assertIn(values["LIVEKIT_API_SECRET"], yaml_first)
            self.assertIn("auto_create: false", yaml_first)
            self.assertIn("enable_loopback_candidate: true", yaml_first)
            self.assertIn("allow_tcp_fallback: true", yaml_first)
            self.assertIn("port: 7880", yaml_first)

    def test_setup_preserves_existing_production_livekit(self):
        setup_local = load_setup_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(
                "DJANGO_DEBUG=0\nMFA_SECRET_KEY=present\n"
                "LIVEKIT_URL=wss://media.example.invalid\n"
                "LIVEKIT_API_URL=https://media.example.invalid\n"
                "LIVEKIT_API_KEY=prod-key\n"
                f"LIVEKIT_API_SECRET={SECRET}\n"
                "LIVEKIT_EXPLICIT_ROOMS_CONFIRMED=1\n"
            )
            setup_local.setup(root)
            self.assertFalse((root / "livekit.local.yaml").exists())
            self.assertIn("wss://media.example.invalid", (root / ".env").read_text())

    def test_setup_appends_to_existing_env_with_empty_livekit(self):
        setup_local = load_setup_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(
                "DJANGO_DEBUG=1\nMFA_SECRET_KEY=present\nLIVEKIT_URL=\nLIVEKIT_API_KEY=\n"
            )
            setup_local.setup(root)
            values = setup_local._parse_env((root / ".env").read_text())
            self.assertEqual(values["LIVEKIT_URL"], "ws://127.0.0.1:7880")
            self.assertTrue(values["LIVEKIT_API_KEY"])
            self.assertTrue((root / "livekit.local.yaml").exists())
