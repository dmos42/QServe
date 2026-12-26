import pytest

from app.audit import ZERO_HASH
from app.canonical import canonical_json, chain_hash, hash_value


def test_cross_language_canonical_vector() -> None:
    value = {"z": 1.0, "a": [0.1, "é", {"😀": 1e-7}], "negative_zero": -0.0}
    assert (
        canonical_json(value)
        == b'{"a":[0.10000000000000001,"\xc3\xa9",{"\xf0\x9f\x98\x80":0.000000099999999999999995}],"negative_zero":0,"z":1}'
    )
    assert hash_value(value) == "245ab887dbfb431df827e29e082fec62e054f9ecb687962962a2c6674c5e0d2d"


def test_cross_language_chain_vector() -> None:
    body = {"id": "event-1", "value": 1.0, "nested": {"b": [True, None, 2.675]}}
    assert (
        chain_hash(ZERO_HASH, body)
        == "8d76a933b8bc04e27a2491e536bbfe191de8f8bb0114e5f6eb6b5cef75d76562"
    )


def test_non_finite_and_unsafe_integers_are_rejected() -> None:
    with pytest.raises(ValueError):
        canonical_json(float("nan"))
    with pytest.raises(ValueError):
        canonical_json(2**53)


def test_integral_float_and_integer_have_the_same_canonical_form() -> None:
    assert canonical_json({"value": 1.0}) == canonical_json({"value": 1})
