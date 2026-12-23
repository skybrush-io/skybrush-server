from base64 import b64encode
from typing import Any
from unittest.mock import Mock

from flockwave.ext.utils import get_json_schema_from_pydantic_model
from pydantic import ValidationError
from pytest import mark, raises

from flockwave.server.config import EXTENSIONS
from flockwave.server.ext.mavlink import schema
from flockwave.server.ext.mavlink.autopilots import ArduCopter
from flockwave.server.ext.mavlink.config import MAVLinkConfig
from flockwave.server.ext.mavlink.driver import MAVLinkDriver
from flockwave.server.ext.mavlink.enums import MAVSeverity
from flockwave.server.ext.mavlink.extension import MAVLinkDronesExtension
from flockwave.server.ext.mavlink.file_upload import (
    DEFAULT_MAX_FILE_UPLOAD_SIZE,
    DEFAULT_MAX_PENDING_FILE_UPLOAD_OPERATIONS,
)
from flockwave.server.ext.mavlink.rssi import RSSIMode
from flockwave.server.ext.mavlink.signing import MAVLinkSigningConfiguration
from flockwave.server.ext.mavlink.types import (
    CONNECTION_PRESETS,
    DEFAULT_ROUTING,
    MAVLinkNetworkSpecification,
    MAVLinkStatusTextTargetSpecification,
)

KEY = bytes(range(32))
"""A valid MAVLink signing key."""


def configure_driver(configuration: dict[str, Any]) -> tuple[MAVLinkDriver, Mock]:
    """Validates the given raw configuration and configures a new driver with it.

    Returns:
        the configured driver and the mock logger of the extension
    """
    extension = MAVLinkDronesExtension()
    extension.log = log = Mock()
    driver = MAVLinkDriver()
    extension.configure_driver(driver, MAVLinkConfig.model_validate(configuration))
    return driver, log


def iter_schema_nodes(node: Any):
    """Yields every dictionary in a JSON schema, recursively."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from iter_schema_nodes(value)
    elif isinstance(node, list):
        for item in node:
            yield from iter_schema_nodes(item)


def test_default_configuration():
    """Validates the configuration of the extension in the default configuration
    of the server.

    Tests that it yields a single network named ``mav`` that listens on the
    default UDP port, has an empty routing table and uses the global ID format.
    """
    config = MAVLinkConfig.model_validate(
        {k: v for k, v in EXTENSIONS["mavlink"].items() if k != "enabled"}
    )

    assert list(config.networks) == ["mav"]
    network = config.networks["mav"]
    assert network.connections == [CONNECTION_PRESETS["default"]]
    assert network.routing == {}
    assert network.id_format == "{0:02}"
    assert network.system_id == 254
    assert config.custom_mode is None
    assert config.max_file_upload_size == DEFAULT_MAX_FILE_UPLOAD_SIZE
    assert (
        config.max_pending_file_upload_operations
        == DEFAULT_MAX_PENDING_FILE_UPLOAD_OPERATIONS
    )


def test_configure_driver():
    """Configures a driver with explicit values for every driver-level setting.

    Tests that each value reaches the corresponding attribute of the driver.
    """
    driver, _ = configure_driver(
        {
            "assume_data_streams_configured": True,
            "autopilot_type": "arducopter",
            "custom_mode": 127,
            "max_file_upload_size": 1024,
            "max_pending_file_upload_operations": 25,
            "use_bulk_parameter_uploads": True,
        }
    )

    assert driver.assume_data_streams_configured
    assert driver.autopilot_factory is ArduCopter
    assert driver.mandatory_custom_mode == 127
    assert driver.max_file_upload_size == 1024
    assert driver.max_pending_file_upload_operations == 25
    assert driver.use_bulk_parameter_uploads


def test_configure_driver_with_defaults():
    """Configures a driver with an empty configuration.

    Tests that the driver keeps the flight mode intact, detects the flight
    controller firmware and uploads one MAVFTP packet at a time.
    """
    driver, log = configure_driver({})

    assert driver.autopilot_factory is None
    assert driver.mandatory_custom_mode is None
    assert driver.max_file_upload_size == DEFAULT_MAX_FILE_UPLOAD_SIZE
    assert driver.max_pending_file_upload_operations == 1
    log.warning.assert_not_called()


def test_deprecated_ardupilot_autopilot_type():
    """Configures a driver with the deprecated ``ardupilot`` flight controller
    firmware.

    Tests that the driver detects the firmware on its own and the extension logs
    a deprecation warning.
    """
    driver, log = configure_driver({"autopilot_type": "ardupilot"})

    assert driver.autopilot_factory is None
    log.warning.assert_called_once()
    assert "deprecated" in log.warning.call_args.args[0]


@mark.parametrize(
    "configuration",
    [
        {"autopilot_type": "betaflight"},
        {"custom_mode": 256},
        {"custom_mode": -1},
        {"max_file_upload_size": -1},
        {"max_pending_file_upload_operations": 0},
        {"max_pending_file_upload_operations": 65},
        {"max_pending_file_upload_operations": "invalid"},
        {"networks": {"mav": {"system_id": 0}}},
        {"networks": {"mav": {"rssi_mode": "magic"}}},
        {"networks": {"mav": "udp-listen://:14550"}},
        {"system_id": 256},
    ],
)
def test_invalid_values_are_rejected(configuration: dict[str, Any]):
    """Validates configurations with an invalid value in one setting.

    Tests that validation fails instead of falling back to a default value.
    """
    with raises(ValidationError):
        MAVLinkConfig.model_validate(configuration)


@mark.parametrize(
    "configuration",
    [
        {"connections": ["default"]},
        {"networks": {"mav": {"routing": {"rtk": "0 1"}}}},
        {"networks": {"mav": {"routing": {"rtk": 0}}}},
        {"networks": {"mav": {"statustext_targets": ["server", "client"]}}},
    ],
)
def test_removed_legacy_formats_are_rejected(configuration: dict[str, Any]):
    """Validates configurations that use a legacy format that is not supported
    any more: top-level connections, routing entries given as a string or as a
    single integer, and STATUSTEXT targets given as a list.

    Tests that validation fails.
    """
    with raises(ValidationError):
        MAVLinkConfig.model_validate(configuration)


@mark.parametrize(
    ("override", "expected"), [(None, "{0:02}"), ("", "{0:02}"), ("uav-{0}", "uav-{0}")]
)
def test_network_id_format_override(override: str | None, expected: str):
    """Validates a network with a missing, empty or explicit ``id_format``
    override, as the web configuration form submits them.

    Tests that a missing or empty override falls back to the extension-wide
    format.
    """
    network: dict[str, Any] = {"connections": ["default"]}
    if override is not None:
        network["id_format"] = override

    config = MAVLinkConfig.model_validate(
        {"id_format": "{0:02}", "networks": {"mav": network}}
    )

    assert config.networks["mav"].id_format == expected


@mark.parametrize(
    ("network_ids", "expected"), [(["mav"], "{0}"), (["mav1", "mav2"], "{1}:{0}")]
)
def test_default_network_id_format(network_ids: list[str], expected: str):
    """Validates one or two networks without an ID format at either level.

    Tests that a single network uses the system ID only, and multiple networks
    put the network ID in front of the system ID to keep the drone IDs unique.
    """
    config = MAVLinkConfig.model_validate(
        {"networks": {network_id: {} for network_id in network_ids}}
    )

    for network_id in network_ids:
        assert config.networks[network_id].id_format == expected


def test_null_network_is_removed():
    """Validates a configuration where one of the two networks is ``null``, as
    when a configuration file removes a network of the default configuration.

    Tests that the network disappears and does not count towards the number of
    networks when the default ID format is derived.
    """
    config = MAVLinkConfig.model_validate({"networks": {"mav": None, "mav2": {}}})

    assert list(config.networks) == ["mav2"]
    assert config.networks["mav2"].id_format == "{0}"


def test_networks_are_sorted_by_id():
    """Validates networks given in reverse alphabetical order.

    Tests that the validated networks are sorted by their IDs. The order keeps
    the network indices stable.
    """
    config = MAVLinkConfig.model_validate({"networks": {"c": {}, "a": {}, "b": {}}})

    assert list(config.networks) == ["a", "b", "c"]


def test_top_level_network_defaults():
    """Validates two networks with top-level defaults for the hidden network
    settings; one network overrides each of them.

    Tests that the network without overrides receives the top-level values, the
    other one keeps its own, and the networks do not share mutable values.
    """
    config = MAVLinkConfig.model_validate(
        {
            "packet_loss": 0.1,
            "routing": {"rtk": [1]},
            "rssi_mode": "none",
            "statustext_targets": {"server": "error"},
            "system_id": 253,
            "networks": {
                "inherit": {},
                "own": {
                    "packet_loss": 0.2,
                    "routing": {"rc": [0]},
                    "rssi_mode": "rtcm_counters",
                    "statustext_targets": {"server": "debug"},
                    "system_id": 252,
                },
            },
        }
    )

    inherit, own = config.networks["inherit"], config.networks["own"]
    assert inherit.packet_loss == 0.1
    assert inherit.routing == {"rtk": [1]}
    assert inherit.rssi_mode is RSSIMode.NONE
    assert inherit.statustext_targets.server == MAVSeverity.ERROR
    assert inherit.system_id == 253

    assert own.packet_loss == 0.2
    assert own.routing == {"rc": [0]}
    assert own.rssi_mode is RSSIMode.RTCM_COUNTERS
    assert own.statustext_targets.server == MAVSeverity.DEBUG
    assert own.system_id == 252

    second = MAVLinkConfig.model_validate(
        {"routing": {"rtk": [1]}, "networks": {"a": {}, "b": {}}}
    )
    assert second.networks["a"].routing is not second.networks["b"].routing


def test_network_defaults():
    """Validates a network without any settings.

    Tests that it gets the default routing table, RSSI mode, STATUSTEXT handling
    and system ID, and that signing is disabled.
    """
    network = MAVLinkConfig.model_validate({"networks": {"mav": {}}}).networks["mav"]

    assert network.connections == []
    assert network.routing == DEFAULT_ROUTING
    assert network.routing is not DEFAULT_ROUTING
    assert network.rssi_mode is RSSIMode.RADIO_STATUS
    assert network.statustext_targets == MAVLinkStatusTextTargetSpecification.DEFAULT
    assert network.system_id == 254
    assert network.signing == MAVLinkSigningConfiguration.DISABLED


def test_connection_presets_are_resolved():
    """Validates a network whose connections mix preset aliases and full URLs.

    Tests that the aliases are replaced with the URLs they stand for and other
    URLs stay intact.
    """
    network = MAVLinkNetworkSpecification.model_validate(
        {"connections": ["default", "apm-sitl", "serial:///dev/ttyUSB0"]}
    )

    assert network.connections == [
        CONNECTION_PRESETS["default"],
        CONNECTION_PRESETS["apm-sitl"],
        "serial:///dev/ttyUSB0",
    ]


@mark.parametrize(
    ("value", "expected"),
    [
        ("notice", MAVSeverity.NOTICE),
        ("NONE", MAVSeverity.NONE),
        (3, 3),
    ],
)
def test_statustext_severity(value: str | int, expected: int):
    """Validates STATUSTEXT targets with a severity given by name, in any case,
    or by number.

    Tests that the severity becomes its numeric value and serializes back to its
    lowercase name.
    """
    targets = MAVLinkStatusTextTargetSpecification.model_validate({"server": value})

    assert targets.server == expected
    assert targets.model_dump()["server"] == MAVSeverity(expected).name.lower()


def test_unknown_statustext_severity_is_rejected():
    """Validates STATUSTEXT targets with an unknown severity name.

    Tests that validation fails.
    """
    with raises(ValidationError, match="Unknown MAVLink severity"):
        MAVLinkStatusTextTargetSpecification.model_validate({"server": "loud"})


@mark.parametrize(
    "key",
    [
        KEY.hex(),
        KEY.hex(":"),
        b64encode(KEY).decode("ascii"),
    ],
)
def test_signing_key_formats(key: str):
    """Validates an enabled signing configuration with the same key in
    hexadecimal format, with separators, and in base64 format.

    Tests that each format decodes to the same 32-byte key.
    """
    signing = MAVLinkSigningConfiguration.model_validate({"enabled": True, "key": key})

    assert signing.key == KEY


@mark.parametrize("key", ["", "not a key!", KEY[:16].hex()])
def test_invalid_signing_key(key: str):
    """Validates signing configurations with a missing, undecodable or short key,
    once with signing enabled and once with signing disabled.

    Tests that an enabled configuration fails validation, while a disabled one
    replaces the key with an empty key.
    """
    with raises(ValidationError):
        MAVLinkSigningConfiguration.model_validate({"enabled": True, "key": key})

    signing = MAVLinkSigningConfiguration.model_validate({"enabled": False, "key": key})
    assert signing.key == b""


def test_invalid_signing_key_in_network_is_rejected():
    """Validates a network with signing enabled and an invalid key.

    Tests that the whole configuration fails validation instead of the network
    being skipped.
    """
    with raises(ValidationError, match="32 bytes long"):
        MAVLinkConfig.model_validate(
            {"networks": {"mav": {"signing": {"enabled": True, "key": "AAAA"}}}}
        )


def test_schema_is_inline():
    """Generates the JSON schema of the configuration the same way as the
    extension manager does.

    Tests that the schema contains no references or unions, as the configuration
    forms of Skybrush clients cannot handle them, and that the hidden settings
    stay hidden.
    """
    json_schema = get_json_schema_from_pydantic_model(schema, extension_name="mavlink")

    for node in iter_schema_nodes(json_schema):
        assert "$ref" not in node
        assert "$defs" not in node
        assert "anyOf" not in node

    properties = json_schema["properties"]
    network_properties = properties["networks"]["additionalProperties"]["properties"]
    for key in ("packet_loss", "routing", "statustext_targets", "system_id"):
        assert key not in properties
    assert "packet_loss" not in network_properties
    assert "ardupilot" not in properties["autopilot_type"]["enum"]


def test_schema_details_for_configuration_form():
    """Generates the JSON schema of the configuration.

    Tests the details that the configuration form relies on: optional settings,
    the defaults that the form offers, severity names and nested objects.
    """
    json_schema = MAVLinkConfig.model_json_schema()
    properties = json_schema["properties"]
    network = properties["networks"]["additionalProperties"]

    assert properties["custom_mode"]["required"] is False
    assert properties["custom_mode"]["default"] == 127
    assert network["properties"]["id_format"]["default"] == ""
    assert "title" not in network

    signing = network["properties"]["signing"]
    assert signing["title"] == "Message signing"
    assert signing["properties"]["key"]["type"] == "string"
    assert "description" not in signing

    statustext = network["properties"]["statustext_targets"]
    assert statustext["default"] == {
        "client": "debug",
        "server": "notice",
        "log_prearm": False,
    }
    assert statustext["properties"]["client"]["default"] == "debug"
    assert statustext["properties"]["server"]["default"] == "notice"
