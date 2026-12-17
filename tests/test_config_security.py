from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.config import load_config
from app.session_store import SessionStore
from tests.helpers import mock_config


class ConfigSecurityTests(unittest.TestCase):
    def test_defaults_to_synthetic_mock_and_loopback(self):
        config = mock_config()
        self.assertEqual(config.mode, "mock")
        self.assertEqual(config.listen_host, "127.0.0.1")
        self.assertEqual(config.active.client_id, "synthetic-public-client")

    def test_defaults_to_epic_sandbox_with_configured_client(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(
                os.environ, {"EPIC_CLIENT_ID": "synthetic-sandbox-client"}, clear=True):
            config_path = Path(temporary) / "config.toml"
            self.assertEqual(load_config(config_path).mode, "sandbox")
            with patch.dict(os.environ, {"APP_ENV": "mock"}):
                self.assertEqual(load_config(config_path).mode, "mock")

    def test_sandbox_https_callback_requires_tls_files(self):
        environment = {"APP_ENV": "sandbox", "EPIC_CLIENT_ID": "synthetic-sandbox-client",
                       "OAUTH_REDIRECT_URI": "https://127.0.0.1:8765/oauth/callback"}
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, environment, clear=True):
            directory = Path(temporary)
            config_path = directory / "config.toml"
            with self.assertRaisesRegex(ValueError, "requires a valid app.tls_certfile"):
                load_config(config_path)
            (directory / "cert.pem").touch()
            (directory / "key.pem").touch()
            with patch.dict(os.environ, {"APP_TLS_CERTFILE": "cert.pem", "APP_TLS_KEYFILE": "key.pem"}):
                config = load_config(config_path)
                self.assertEqual(config.local_origin, "https://127.0.0.1:8765")
                self.assertEqual(config.tls_certfile, directory / "cert.pem")
                self.assertEqual(config.tls_keyfile, directory / "key.pem")
                with patch.dict(os.environ, {"OAUTH_REDIRECT_URI": "https://example.org:8765/oauth/callback"}):
                    with self.assertRaisesRegex(ValueError, "loopback HTTP or HTTPS"):
                        load_config(config_path)

    def test_rejects_non_loopback_bind(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, clear=True):
            path = Path(temporary) / "config.toml"
            path.write_text('''[app]\nmode="mock"\nlisten_host="0.0.0.0"\nlisten_port=8765\n\n[mock]\nfhir_base_url="http://mock.fhir.local/r4"\nclient_id="synthetic"\nredirect_uri="http://localhost:8765/oauth/callback"\nsmart_scope_version="2"\n\n[sandbox]\nfhir_base_url="https://fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4"\nclient_id="sandbox"\nredirect_uri="http://localhost:8765/oauth/callback"\nsmart_scope_version="2"\n\n[production]\nfhir_base_url="https://example.invalid/r4"\nclient_id="production"\nredirect_uri="https://example.invalid/callback"\nsmart_scope_version="2"\n''')
            with self.assertRaises(ValueError):
                load_config(path)

    def test_production_mode_is_unavailable(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, clear=True):
            path = Path(temporary) / "config.toml"
            path.write_text('''[app]\nmode="production"\nlisten_host="127.0.0.1"\nlisten_port=8765\n\n[mock]\nfhir_base_url="http://mock.fhir.local/r4"\nclient_id="synthetic"\nredirect_uri="http://localhost:8765/oauth/callback"\nsmart_scope_version="2"\n\n[sandbox]\nfhir_base_url="https://fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4"\nclient_id="sandbox"\nredirect_uri="http://localhost:8765/oauth/callback"\nsmart_scope_version="2"\n\n[production]\nfhir_base_url="https://example.invalid/r4"\nclient_id="production"\nredirect_uri="https://example.invalid/callback"\nsmart_scope_version="2"\n''')
            with self.assertRaisesRegex(ValueError, "disabled"):
                load_config(path)

    def test_expired_process_session_is_discarded(self):
        store = SessionStore()
        session = store.create()
        session.created_at -= 3601
        self.assertIsNone(store.get(session.session_id))


if __name__ == "__main__":
    unittest.main()
