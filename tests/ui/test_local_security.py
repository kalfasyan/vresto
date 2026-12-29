"""The local app has no login, so it must stay on this computer and keep saved secrets out of the page."""

import asyncio
import stat
import sys
from unittest.mock import MagicMock, patch

import pytest

from vresto.api.env_loader import write_env_file
from vresto.ui.runtime import webserver_host
from vresto.ui.widgets.credentials_menu import CredentialsMenu


@pytest.mark.parametrize(
    ("host", "public", "expected"),
    [("", "", "127.0.0.1"), ("", "1", "0.0.0.0"), ("0.0.0.0", "", "0.0.0.0")],
)
def test_webserver_host(monkeypatch, host, public, expected):
    monkeypatch.setenv("NICEGUI_WEBSERVER_HOST", host)
    monkeypatch.setenv("VRESTO_PUBLIC_MODE", public)
    assert webserver_host() == expected


@pytest.fixture
def menu(monkeypatch, tmp_path):
    for name, value in {
        "COPERNICUS_USERNAME": "me",
        "COPERNICUS_PASSWORD": "saved-pw",
        "COPERNICUS_S3_ACCESS_KEY": "saved-id",
        "COPERNICUS_S3_SECRET_KEY": "saved-key",
    }.items():
        monkeypatch.setenv(name, value)
    return CredentialsMenu(env_path=tmp_path / ".env")


def test_saved_secrets_are_not_sent_to_the_browser(menu):
    with patch("vresto.ui.widgets.credentials_menu.ui") as ui:
        menu.create()
    assert "saved-pw" not in str(ui.mock_calls)
    assert "saved-key" not in str(ui.mock_calls)


def _save(menu, username, password, access_key, secret_key):
    menu.backend_select = None
    menu.username_input = MagicMock(value=username)
    menu.password_input = MagicMock(value=password)
    menu.access_key_input = MagicMock(value=access_key)
    menu.secret_key_input = MagicMock(value=secret_key)
    menu.status_label = MagicMock()
    with patch("vresto.ui.widgets.credentials_menu.ui"), patch.object(menu, "_save_credentials_to_env", return_value=True) as save:
        asyncio.run(menu._handle_save())
    return save


def test_empty_secrets_keep_the_saved_ones(menu):
    saved = _save(menu, "me", "", "saved-id", "").call_args.kwargs
    assert (saved["password"], saved["secret_key"]) == ("saved-pw", "saved-key")


def test_another_account_needs_its_own_password(menu):
    _save(menu, "someone-else", "", "", "").assert_not_called()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_env_file_is_private(tmp_path):
    path = tmp_path / ".env"
    path.write_text("A=1\n")
    path.chmod(0o644)
    write_env_file(path, {"A": "2"})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
