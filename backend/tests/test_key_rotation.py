import base64

from pydantic import SecretStr

from app.config import get_settings
from app.services.signing import SigningService, get_signing_service, parse_private_key
from tests.conftest import Environment


def test_previous_signing_keys_remain_verifiable(env: Environment, monkeypatch) -> None:
    old_raw = bytes(range(32))
    new_raw = bytes(range(32, 64))
    old_service = SigningService(parse_private_key(old_raw))
    payload = {"record": "signed-before-rotation", "value": 1.0}
    signature = old_service.sign_value(payload)
    settings = get_settings()
    monkeypatch.setattr(
        settings, "signing_private_key", SecretStr(base64.b64encode(new_raw).decode())
    )
    monkeypatch.setattr(settings, "signing_previous_keys", [base64.b64encode(old_raw).decode()])
    get_signing_service.cache_clear()
    try:
        current = get_signing_service()
        assert current.key_id() != old_service.key_id()
        assert current.verify_value(payload, signature)
        assert not current.verify_value({"record": "tampered"}, signature)
        assert len(current.verification_public_keys()) == 2
        response = env.client.get("/api/security/public-keys")
        assert response.status_code == 200
        assert len(response.json()["keys"]) == 2
        assert current.sign_value(payload) != signature
    finally:
        get_signing_service.cache_clear()
