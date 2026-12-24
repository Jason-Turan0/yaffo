import pytest

from yaffo.lib.secrets import InMemorySecrets, SecretUnavailable
from yaffo.lib.site_agents.api_keys import ApiKeys
from yaffo.lib.site_agents.model_clients import providers

pytestmark = pytest.mark.unit

STORED_AS = providers.get_provider("openai").keychain_key


class CountingSecrets(InMemorySecrets):
    reads = 0

    def get(self, name):
        self.reads += 1
        return super().get(name)


def test_the_environment_wins_and_the_store_is_not_read():
    secrets = CountingSecrets({STORED_AS: "stored"})
    assert ApiKeys(secrets, {"OPENAI_API_KEY": "env"}).get("openai") == "env"
    assert secrets.reads == 0


def test_a_stored_key_is_read_once_and_only_when_asked_for():
    secrets = CountingSecrets({STORED_AS: "stored"})
    keys = ApiKeys(secrets, {})
    assert secrets.reads == 0
    assert [keys.get("openai"), keys.get("openai")] == ["stored", "stored"]
    assert secrets.reads == 1


def test_a_missing_key_is_remembered_until_one_is_saved_or_cleared():
    secrets = CountingSecrets()
    keys = ApiKeys(secrets, {})
    assert keys.get("openai") is None and keys.get("openai") is None
    assert secrets.reads == 1
    keys.set("openai", "new")
    assert keys.get("openai") == "new" and secrets.values == {STORED_AS: "new"}
    keys.clear("openai")
    assert keys.get("openai") is None and secrets.values == {}


def test_a_store_that_cannot_be_read_means_no_key():
    class Locked(InMemorySecrets):
        def get(self, name):
            raise SecretUnavailable("the user said no")

    assert ApiKeys(Locked(), {}).get("openai") is None


def test_an_unknown_provider_has_no_key():
    assert ApiKeys(InMemorySecrets(), {}).get("nope") is None
