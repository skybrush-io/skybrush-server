from typing import Any

from pytest import mark

from flockwave.server.ext.location import (
    Location,
    _extract_fallback_location_from_configuration,
)


def test_fixed_location_with_accuracy():
    """Extracts the fallback location from a `fixed` configuration object with a
    position and an accuracy.

    Tests that the position and the configured accuracy end up in the location.
    """
    location = _extract_fallback_location_from_configuration(
        {"position": [47.5, 19.0, 120.0], "accuracy": 2.5}
    )

    assert location.position is not None
    assert location.position.lat == 47.5
    assert location.position.lon == 19.0
    assert location.position.amsl == 120.0
    assert location.accuracy == 2.5


@mark.parametrize(
    "extra",
    [{}, {"accuracy": -1}, {"accuracy": "high"}, {"fixed": 3}],
)
def test_fixed_location_with_unknown_accuracy(extra: dict[str, Any]):
    """Extracts the fallback location from a `fixed` configuration object whose
    accuracy is missing, negative or not a number, or appears under the wrong
    key.

    Tests that the accuracy is replaced with -1.
    """
    location = _extract_fallback_location_from_configuration(
        {"position": [47.5, 19.0, 120.0], **extra}
    )

    assert location.accuracy == -1


def test_fixed_location_without_configuration():
    """Extracts the fallback location from a missing `fixed` configuration
    object.

    Tests that the location is unknown.
    """
    assert _extract_fallback_location_from_configuration(None) is Location.UNKNOWN
