import stat

import keyring
import pytest
from keyring.errors import KeyringError, PasswordDeleteError

from yaffo.lib.secrets import FileSecrets, KeychainSecrets, NoSecrets, SecretUnavailable, secret_store
from yaffo.lib.sync import secrets_store

pytestmark = pytest.mark.unit


def test_the_file_is_private_and_shared_between_processes(tmp_path):
    path = tmp_path / "sandbox" / "secrets.json"
    web, worker = FileSecrets(path), FileSecrets(path)

    web.set("a", "1")
    web.set("b", "2")

    assert worker.get("a") == "1" and stat.S_IMODE(path.stat().st_mode) == 0o600
    worker.delete("a")
    worker.delete("missing")
    assert web.get("a") is None and web.get("b") == "2"


def test_the_keychain_keeps_the_names_it_always_had(monkeypatch):
    saved = {}
    monkeypatch.setattr(keyring, "set_password", lambda service, name, value: saved.update({(service, name): value}))
    monkeypatch.setattr(keyring, "get_password", lambda service, name: saved.get((service, name)))

    KeychainSecrets().set("anthropic_api_key", "k")

    assert saved == {("yaffo", "anthropic_api_key"): "k"}
    assert KeychainSecrets().get("anthropic_api_key") == "k"


def test_keychain_errors_are_unavailable_but_a_missing_entry_can_be_deleted(monkeypatch):
    def fail(error):
        def call(*_args):
            raise error
        return call

    monkeypatch.setattr(keyring, "get_password", fail(KeyringError("locked")))
    monkeypatch.setattr(keyring, "delete_password", fail(PasswordDeleteError("not found")))
    with pytest.raises(SecretUnavailable):
        KeychainSecrets().get("a")
    KeychainSecrets().delete("a")


def test_no_secrets_reads_nothing_and_refuses_changes():
    assert NoSecrets().get("a") is None
    with pytest.raises(SecretUnavailable):
        NoSecrets().set("a", "1")
    with pytest.raises(SecretUnavailable):
        NoSecrets().delete("a")


def test_the_environment_chooses_the_sandbox_file(tmp_path):
    assert isinstance(secret_store({}), KeychainSecrets)
    assert isinstance(secret_store({"YAFFO_SYNC_SECRETS_FILE": str(tmp_path / "s.json")}), FileSecrets)


def test_a_connection_secret_that_is_not_json_is_ignored(tmp_path):
    store = FileSecrets(tmp_path / "s.json")
    store.set("ref", "not json")
    assert secrets_store.load_secret(store, "ref") is None
    secrets_store.store_secret(store, "ref", {"access_token": "t"})
    assert secrets_store.load_secret(store, "ref") == {"access_token": "t"}
