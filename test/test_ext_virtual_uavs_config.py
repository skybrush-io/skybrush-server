from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

from pydantic import ValidationError
from pytest import approx, mark, raises

from flockwave.server.config import EXTENSIONS
from flockwave.server.ext.virtual_uavs.config import (
    TakeoffAreaConfig,
    VirtualUAVsConfig,
)
from flockwave.server.ext.virtual_uavs.extension import VirtualUAVProviderExtension
from flockwave.server.ext.virtual_uavs.placement import place_drones


def load_extension(configuration: dict[str, Any]) -> VirtualUAVProviderExtension:
    """Validates the given raw configuration and loads a new extension instance
    with it into a fake application.
    """
    extension = VirtualUAVProviderExtension()
    app = SimpleNamespace(uav_driver_registry=Mock(), import_api=Mock())
    extension.on_app_changed(None, app)
    extension.load(
        app,  # ty:ignore[invalid-argument-type]
        VirtualUAVsConfig.model_validate(configuration),
        Mock(),
    )
    return extension


def test_default_configuration():
    """Validates the configuration of the extension in the default configuration
    of the server.

    Tests that the values are the same as the defaults of the model. The model
    defaults were chosen to match the default configuration.
    """
    raw = {k: v for k, v in EXTENSIONS["virtual_uavs"].items() if k != "enabled"}

    assert VirtualUAVsConfig.model_validate(raw) == VirtualUAVsConfig()


def test_load_extension():
    """Loads the extension with three UAVs in a line, custom IDs, a fixed
    orientation and an origin without altitude.

    Tests that the UAVs are created with the configured IDs and headings, and
    that the driver and the status update delay are configured.
    """
    extension = load_extension(
        {
            "count": 3,
            "delay": 0.5,
            "id_format": "V{0}",
            "orientation": 90,
            "origin": [19.0, 47.5],
            "takeoff_area": {"type": "line", "spacing": 2},
            "arm_after_boot": False,
            "wind": False,
        }
    )

    assert [uav.id for uav in extension.uavs] == ["V0", "V1", "V2"]
    assert all(uav.status.heading == approx(90) for uav in extension.uavs)
    assert extension.delay == 0.5
    assert extension.driver is not None
    assert extension.driver.wind is None
    assert not extension.driver.uavs_armed_after_boot


def test_center_is_rejected():
    """Validates a configuration that uses the removed ``center`` key.

    Tests that validation fails instead of the drones being placed silently at
    the default origin.
    """
    with raises(ValidationError, match="use 'origin' instead"):
        VirtualUAVsConfig.model_validate({"center": [19.0, 47.5, 100]})


@mark.parametrize(
    ("value", "enabled"),
    [(True, True), (False, False), (None, False), ({"speed": 2}, True)],
)
def test_wind_short_form(value: Any, enabled: bool):
    """Validates the wind configuration in its short forms and in its full form.

    Tests that ``true`` turns the wind on, ``false`` and ``null`` turn it off,
    and the full form keeps the default settings it does not override.
    """
    wind = VirtualUAVsConfig.model_validate({"wind": value}).wind

    assert wind.enabled is enabled
    assert wind.direction == 270


@mark.parametrize(
    "takeoff_area",
    [
        {"type": "grid", "spacing": [3, 4], "rows": 2},
        {"type": "circle", "radius": 10},
        {"type": "line", "spacing": 1.5},
        {
            "type": "explicit",
            "coordinates": [[0, 0], [1, 0, 2], [2, 0], [3, 0], [4, 0]],
        },
    ],
)
def test_valid_takeoff_areas(takeoff_area: dict[str, Any]):
    """Validates takeoff areas with every placement type and their hidden
    settings, for the default number of drones.

    Tests that validation succeeds and the placement arguments place every
    drone.
    """
    config = VirtualUAVsConfig.model_validate({"takeoff_area": takeoff_area})

    arguments = config.takeoff_area.get_placement_arguments()
    assert len(place_drones(config.count, **arguments)) == config.count


@mark.parametrize(
    ("takeoff_area", "message"),
    [
        ({"type": "circle", "rows": 2}, "do not use rows"),
        ({"type": "grid", "radius": 3}, "do not use radius"),
        ({"type": "line", "spacing": [1, 2]}, "separate spacing"),
        ({"type": "explicit"}, "need coordinates"),
        ({"type": "explicit", "coordinates": [[0, 0]], "spacing": 2}, "spacing"),
        ({"type": "explicit", "coordinates": [[0, 0], [1, 1]]}, "at least 5"),
        ({"type": "circle", "radius": -1}, "radius must be positive"),
        ({"type": "hexagon"}, "type"),
    ],
)
def test_invalid_takeoff_areas(takeoff_area: dict[str, Any], message: str):
    """Validates takeoff areas with settings that do not fit their type, an
    explicit area without coordinates or with too few coordinates, a negative
    radius and an unknown type.

    Tests that validation fails with an error that names the problem.
    """
    with raises(ValidationError, match=message):
        VirtualUAVsConfig.model_validate({"takeoff_area": takeoff_area})


@mark.parametrize(
    "configuration",
    [
        {"count": -1},
        {"delay": -0.1},
        {"origin": [19.0]},
        {"origin": [19.0, 47.5, 100, 1]},
        {"type": "xyz"},
        {"wind": {"speed": -1}},
        {"wind": {"direction": 361}},
    ],
)
def test_invalid_values_are_rejected(configuration: dict[str, Any]):
    """Validates configurations with an invalid value in one setting.

    Tests that validation fails.
    """
    with raises(ValidationError):
        VirtualUAVsConfig.model_validate(configuration)


def test_schema_hides_advanced_settings():
    """Generates the JSON schema of the configuration.

    Tests that the coordinate system type and the hidden takeoff area settings
    stay hidden, the form does not offer explicit placement, and the origin
    asks for three coordinates.
    """
    properties = VirtualUAVsConfig.model_json_schema()["properties"]
    takeoff_area = properties["takeoff_area"]["properties"]

    assert "type" not in properties
    assert set(takeoff_area) == {"spacing", "type"}
    assert takeoff_area["type"]["enum"] == ["circle", "line", "grid"]
    assert takeoff_area["spacing"]["type"] == "number"
    assert properties["origin"]["minItems"] == 3


def test_takeoff_area_defaults():
    """Creates a takeoff area without settings.

    Tests that it is a grid with a spacing of 5 meters.
    """
    assert TakeoffAreaConfig().get_placement_arguments() == {
        "type": "grid",
        "spacing": 5,
    }


@mark.parametrize(
    ("takeoff_area", "expected"),
    [
        (
            {"type": "grid", "spacing": [3, 4], "rows": 2},
            {"type": "grid", "spacing": (3, 4), "rows": 2},
        ),
        (
            {"type": "circle", "radius": 10},
            {"type": "circle", "spacing": 5, "radius": 10},
        ),
        (
            {"type": "explicit", "coordinates": [[0, 0]]},
            {"type": "explicit", "coordinates": [[0, 0]]},
        ),
    ],
)
def test_placement_arguments_include_hidden_settings(
    takeoff_area: dict[str, Any], expected: dict[str, Any]
):
    """Creates takeoff areas with the hidden settings of grids, circles and
    explicit placement.

    Tests that the hidden settings reach the placement function, and explicit
    placement receives no spacing.
    """
    area = TakeoffAreaConfig.model_validate(takeoff_area)

    assert area.get_placement_arguments() == expected
