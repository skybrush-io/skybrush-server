from typing import Any

from pydantic import ValidationError
from pytest import mark, raises

from flockwave.server.ext.location import (
    Location,
    LocationConfig,
    _extract_fallback_location_from_configuration,
)


def extract(fixed: dict[str, Any] | None) -> Location:
    """Validates a configuration with the given `fixed` object and extracts the
    fallback location from it.
    """
    config = LocationConfig.model_validate({"fixed": fixed})
    return _extract_fallback_location_from_configuration(config.fixed)


def test_fixed_location_with_accuracy():
    """Extracts the fallback location from a `fixed` configuration object with a
    position and an accuracy.

    Tests that the position and the configured accuracy end up in the location.
    """
    location = extract({"position": [47.5, 19.0, 120.0], "accuracy": 2.5})

    assert location.position is not None
    assert location.position.lat == 47.5
    assert location.position.lon == 19.0
    assert location.position.amsl == 120.0
    assert location.accuracy == 2.5


def test_fixed_location_without_accuracy():
    """Extracts the fallback location from a `fixed` configuration object
    without an accuracy.

    Tests that the accuracy is replaced with -1.
    """
    assert extract({"position": [47.5, 19.0, 120.0]}).accuracy == -1


def test_fixed_location_without_altitude():
    """Extracts the fallback location from a `fixed` configuration object whose
    position has no altitude.

    Tests that the location has no altitude.
    """
    location = extract({"position": [47.5, 19.0]})

    assert location.position is not None
    assert location.position.amsl is None


@mark.parametrize(
    "fixed",
    [
        {"position": [47.5, 19.0, 120.0], "accuracy": -1},
        {"position": [47.5, 19.0, 120.0], "accuracy": "high"},
        {"position": [47.5]},
        {"position": [47.5, 19.0, 120.0, 0.0]},
        {"accuracy": 1},
    ],
)
def test_invalid_fixed_location_is_rejected(fixed: dict[str, Any]):
    """Validates `fixed` configuration objects with a negative or non-numeric
    accuracy, a position that is too short or too long, or no position.

    Tests that validation fails.
    """
    with raises(ValidationError):
        LocationConfig.model_validate({"fixed": fixed})


def test_fixed_location_without_configuration():
    """Extracts the fallback location from a missing `fixed` configuration
    object.

    Tests that the location is unknown.
    """
    assert extract(None) is Location.UNKNOWN
