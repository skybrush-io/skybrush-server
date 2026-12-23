"""Tests of the Pydantic configuration models of the smaller extensions."""

from importlib import import_module
from typing import Any

from flockwave.ext.utils import get_json_schema_from_pydantic_model
from pydantic import BaseModel, ValidationError
from pytest import mark, raises

import flockwave.server.ext.ssdp.extension as ssdp_extension
import flockwave.server.ports as ports
from flockwave.server.ext.audit_log import AuditLogConfig
from flockwave.server.ext.auth_basic import (
    BasicAuthenticationConfig,
    PasswordDataSourceConfig,
    create_validator_from_config,
)
from flockwave.server.ext.auth_jwt import JWTAuthenticationConfig
from flockwave.server.ext.auto_shutdown import AutoShutdownConfig
from flockwave.server.ext.connection_limits import ConnectionLimitsConfig
from flockwave.server.ext.events.config import (
    DEFAULT_COALESCING_DELAY,
    EventsConfig,
)
from flockwave.server.ext.fd import FDConfig
from flockwave.server.ext.frontend.config import FrontendConfig
from flockwave.server.ext.http_server.config import HTTPServerConfig
from flockwave.server.ext.logging import LoggingConfig
from flockwave.server.ext.motion_capture.config import MotionCaptureConfig
from flockwave.server.ext.motion_capture.mapping import (
    NameRemapping,
    NameRemappingRuleType,
)
from flockwave.server.ext.rc import RCConfig
from flockwave.server.ext.rc_udp import RCUDPConfig
from flockwave.server.ext.show.config import DroneShowExtensionConfig, StartMethod
from flockwave.server.ext.socketio.config import SocketIOConfig
from flockwave.server.ext.ssdp.config import SSDPConfig
from flockwave.server.ext.tcp import TCPConfig
from flockwave.server.ext.timesync.config import TimeSyncConfig
from flockwave.server.ext.timesync.constants import (
    DEFAULT_OFFSET_LOG_THRESHOLD,
    DEFAULT_SOURCE_EXPIRY_THRESHOLD,
    DEFAULT_SYNC_THRESHOLD,
)
from flockwave.server.ext.udp import UDPConfig
from flockwave.server.ext.unix import UnixDomainSocketConfig
from flockwave.server.ext.virtual_clocks import VirtualClocksConfig
from flockwave.server.ext.virtual_connections import VirtualConnectionsConfig

PYDANTIC_EXTENSIONS = (
    "audit_log",
    "auth",
    "auth_basic",
    "auth_jwt",
    "auto_shutdown",
    "connection_limits",
    "debug",
    "events",
    "fd",
    "frontend",
    "gps",
    "http",
    "http_server",
    "insomnia",
    "kp_index",
    "location",
    "location_from_uavs",
    "logging",
    "mavlink",
    "motion_capture",
    "rc",
    "rc_udp",
    "show",
    "socketio",
    "ssdp",
    "tcp",
    "timesync",
    "udp",
    "unix",
    "virtual_clocks",
    "virtual_connections",
    "virtual_uavs",
)
"""Extensions that declare their configuration with a Pydantic model."""


def iter_schema_nodes(node: Any):
    """Yields every dictionary in a JSON schema, recursively."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from iter_schema_nodes(value)
    elif isinstance(node, list):
        for item in node:
            yield from iter_schema_nodes(item)


@mark.parametrize("name", PYDANTIC_EXTENSIONS)
def test_schema_is_pydantic_model_and_inline(name: str):
    """Generates the JSON schema of each extension with a Pydantic configuration
    model the same way as the extension manager does.

    Tests that the schema is a Pydantic model and the generated schema contains
    no references or unions. The configuration forms of Skybrush clients cannot
    handle either.
    """
    schema = import_module(f"flockwave.server.ext.{name}").schema
    assert issubclass(schema, BaseModel)

    json_schema = get_json_schema_from_pydantic_model(schema, extension_name=name)
    for node in iter_schema_nodes(json_schema):
        assert "$ref" not in node
        assert "$defs" not in node
        assert "anyOf" not in node


@mark.parametrize(
    ("model", "expected"),
    [
        (EventsConfig, {"coalescing_delay": DEFAULT_COALESCING_DELAY}),
        (
            TimeSyncConfig,
            {
                "sync_threshold": DEFAULT_SYNC_THRESHOLD,
                "source_expiry_threshold": DEFAULT_SOURCE_EXPIRY_THRESHOLD,
                "offset_log_threshold": DEFAULT_OFFSET_LOG_THRESHOLD,
            },
        ),
        (AutoShutdownConfig, {"timeout": 300}),
        (
            ConnectionLimitsConfig,
            {"max_clients": 0, "max_duration": 0, "auth_deadline": 0},
        ),
        (UnixDomainSocketConfig, {"pool_size": 1000}),
        (FDConfig, {"in_": 0, "out": 1}),
        (VirtualClocksConfig, {"ids": []}),
        (VirtualConnectionsConfig, {"count": 0, "id_format": "virtualConnection{0}"}),
        (RCConfig, {"debug": False}),
        (FrontendConfig, {"path": "", "route": "/app"}),
        (AuditLogConfig, {"max_age": 365}),
        (
            DroneShowExtensionConfig,
            {
                "default_start_method": StartMethod.RC,
                "point_of_no_return_seconds": -10,
            },
        ),
        (
            LoggingConfig,
            {"folder": "", "format": "tabular", "size": 1000000, "keep": 7},
        ),
        (TCPConfig, {"host": "", "port": None, "pool_size": 1000}),
        (UDPConfig, {"host": "", "port": None, "pool_size": 1000}),
        (SocketIOConfig, {"protocols": ["socketio-v4", "socketio-v5"]}),
        (
            RCUDPConfig,
            {
                "host": "127.0.0.1",
                "port": None,
                "bytes_per_channel": 2,
                "endianness": "little",
                "range": None,
                "timeout": 1,
            },
        ),
        (BasicAuthenticationConfig, {"sources": []}),
        (MotionCaptureConfig, {"frame_rate": 10}),
        (
            HTTPServerConfig,
            {
                "host": "localhost",
                "port": None,
                "certfile": None,
                "keyfile": None,
                "websocket_max_message_size": 100 * 1024 * 1024,
                "startup_delay": 0,
            },
        ),
        (
            SSDPConfig,
            {"label": None, "multicast_group": "239.255.255.250", "port": None},
        ),
    ],
)
def test_defaults_match_previous_behaviour(
    model: type[BaseModel], expected: dict[str, Any]
):
    """Validates an empty configuration for each model.

    Tests that the defaults are the same values that the extensions used when
    they read the raw configuration dictionary.
    """
    config = model.model_validate({})

    for key, value in expected.items():
        assert getattr(config, key) == value


def test_unix_socket_default_path():
    """Validates an empty configuration of the unix extension.

    Tests that the socket is placed in the temporary directory of the system.
    """
    assert UnixDomainSocketConfig().path.endswith("skybrushd.sock")


@mark.parametrize(
    ("model", "configuration"),
    [
        (EventsConfig, {"coalescing_delay": -1}),
        (TimeSyncConfig, {"sync_threshold": -0.1}),
        (TimeSyncConfig, {"source_expiry_threshold": 0}),
        (AutoShutdownConfig, {"timeout": -5}),
        (AutoShutdownConfig, {"timeout": "soon"}),
        (ConnectionLimitsConfig, {"max_clients": -1}),
        (ConnectionLimitsConfig, {"max_duration": -1}),
        (UnixDomainSocketConfig, {"pool_size": 0}),
        (FDConfig, {"in": -1}),
        (VirtualClocksConfig, {"ids": "clock"}),
        (VirtualConnectionsConfig, {"count": -1}),
        (AuditLogConfig, {"max_age": -1}),
        (DroneShowExtensionConfig, {"default_start_method": "manual"}),
        (DroneShowExtensionConfig, {"point_of_no_return_seconds": "soon"}),
        (LoggingConfig, {"format": "xml"}),
        (LoggingConfig, {"size": -1}),
        (LoggingConfig, {"keep": -1}),
        (TCPConfig, {"port": 0}),
        (TCPConfig, {"port": 65536}),
        (UDPConfig, {"pool_size": 0}),
        (SocketIOConfig, {"protocols": ["socketio-v3"]}),
        (SocketIOConfig, {"protocols": "socketio-v4"}),
        (RCUDPConfig, {"bytesPerChannel": 3}),
        (RCUDPConfig, {"endianness": "middle"}),
        (RCUDPConfig, {"range": [0, 1, 2]}),
        (RCUDPConfig, {"timeout": -1}),
        (BasicAuthenticationConfig, {"sources": [{"type": "ldap", "value": "x"}]}),
        (BasicAuthenticationConfig, {"sources": [{"type": "single", "value": "u"}]}),
        (BasicAuthenticationConfig, {"sources": [{"type": "htpasswd", "value": ""}]}),
        (BasicAuthenticationConfig, {"sources": [{"type": "htpasswd"}]}),
        (BasicAuthenticationConfig, {"sources": {"type": "htpasswd"}}),
        (MotionCaptureConfig, {"frame_rate": "fast"}),
        (MotionCaptureConfig, {"mapping": {"rules": [{"type": "rename"}]}}),
        (
            MotionCaptureConfig,
            {"mapping": {"rules": [{"type": "regex", "value": "("}]}},
        ),
        (HTTPServerConfig, {"port": 0}),
        (HTTPServerConfig, {"startup_delay": -1}),
        (HTTPServerConfig, {"websocket_max_message_size": 0}),
        (SSDPConfig, {"port": 70000}),
    ],
)
def test_invalid_values_are_rejected(
    model: type[BaseModel], configuration: dict[str, Any]
):
    """Validates configurations with an invalid value in one setting.

    Tests that validation fails.
    """
    with raises(ValidationError):
        model.model_validate(configuration)


def test_fd_accepts_keyword_alias():
    """Validates fd configurations that use the ``in`` key of the configuration
    file and the ``in_`` attribute name.

    Tests that both set the input file descriptor, and that the schema uses
    ``in``.
    """
    assert FDConfig.model_validate({"in": 3, "out": 4}).in_ == 3
    assert FDConfig(in_=5, out=6).in_ == 5
    assert "in" in FDConfig.model_json_schema()["properties"]


def test_fd_rejects_same_file_descriptors():
    """Validates an fd configuration where the input and output file descriptors
    are the same.

    Tests that validation fails instead of the extension failing when it runs.
    """
    with raises(ValidationError, match="must differ"):
        FDConfig.model_validate({"in": 1, "out": 1})


def test_rc_debug_is_hidden():
    """Generates the JSON schema of the rc configuration.

    Tests that the debug flag can be set but the form does not show it.
    """
    assert RCConfig.model_validate({"debug": True}).debug
    assert RCConfig.model_json_schema().get("properties", {}) == {}


def test_jwt_secret_is_required():
    """Validates a JWT configuration without a shared secret.

    Tests that validation fails.
    """
    with raises(ValidationError, match="secret"):
        JWTAuthenticationConfig.model_validate({})


@mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("skybrush", ["skybrush"]),
        (["a", "b"], ["a", "b"]),
        ([], None),
    ],
)
def test_jwt_issuer_and_audience(value: Any, expected: list[str] | None):
    """Validates JWT configurations with a missing issuer and audience, a single
    string, a list of strings and an empty list.

    Tests that a single string becomes a list with one item, and an empty list
    means the same as a missing value.
    """
    configuration: dict[str, Any] = {"secret": "s3cr3t"}
    if value is not None:
        configuration["issuer"] = value
        configuration["audience"] = value

    config = JWTAuthenticationConfig.model_validate(configuration)

    assert config.issuer == expected
    assert config.audience == expected


@mark.parametrize(
    ("model", "service"),
    [(TCPConfig, "tcp"), (UDPConfig, "udp"), (RCUDPConfig, "rcin")],
)
def test_port_default_follows_base_port(
    model: type[BaseModel], service: str, monkeypatch
):
    """Generates the JSON schema of an extension with an optional port, with
    two different base ports.

    Tests that the form offers the port derived from the base port in effect
    when the schema is generated, that generating the schema leaves the base
    port modifiable, and that the field stays optional and keeps its position
    in the form.
    """
    monkeypatch.setattr(ports, "BASE_PORT", 5000)
    monkeypatch.setattr(ports, "_BASE_PORT_USED", False)

    port = model.model_json_schema()["properties"]["port"]
    assert port["default"] == ports.suggest_port_number_for_service(
        service, base_port=5000
    )
    assert port["required"] is False
    assert port["propertyOrder"] == 20
    assert not ports._BASE_PORT_USED

    ports.set_base_port(6000)
    port = model.model_json_schema()["properties"]["port"]
    assert port["default"] == ports.suggest_port_number_for_service(
        service, base_port=6000
    )


def test_logging_accepts_console_formats():
    """Validates logging configurations with formats that the configuration form
    does not offer.

    Tests that every formatter style is accepted, and the form offers the
    tabular and JSON formats only.
    """
    for format in ("fancy", "colorful", "plain", "symbolic"):
        assert LoggingConfig.model_validate({"format": format}).format == format

    schema = LoggingConfig.model_json_schema()
    assert schema["properties"]["format"]["enum"] == ["tabular", "json"]


def test_rc_udp_aliases_and_normalization():
    """Validates an rc_udp configuration that uses the camelCase key of the
    channel width, an uppercase endianness and a channel range.

    Tests that the values are parsed, the endianness is converted to lowercase,
    and the schema keeps the camelCase key and the range without a default.
    """
    config = RCUDPConfig.model_validate(
        {"bytesPerChannel": 1, "endianness": "BIG", "range": [1000, 2000]}
    )

    assert config.bytes_per_channel == 1
    assert config.endianness == "big"
    assert config.range == (1000, 2000)

    properties = RCUDPConfig.model_json_schema()["properties"]
    assert "bytesPerChannel" in properties
    assert "default" not in properties["range"]
    assert properties["range"]["required"] is False
    assert "enum" not in properties["bytesPerChannel"]


def test_show_point_of_no_return_keeps_fractions():
    """Validates a show configuration with a fractional point of no return.

    Tests that the value is not truncated to an integer.
    """
    config = DroneShowExtensionConfig.model_validate(
        {"default_start_method": "auto", "point_of_no_return_seconds": -10.5}
    )

    assert config.default_start_method is StartMethod.AUTO
    assert config.point_of_no_return_seconds == -10.5


def test_auth_basic_single_source():
    """Validates an auth_basic configuration with an explicit username-password
    pair and creates its validator.

    Tests that the validator accepts the configured pair only.
    """
    config = BasicAuthenticationConfig.model_validate(
        {"sources": [{"type": "single", "value": "user secret password"}]}
    )
    validator = create_validator_from_config(config.sources[0])

    assert validator("user", "secret password")
    assert not validator("user", "wrong")


def test_auth_basic_missing_htpasswd_file_is_a_runtime_error(tmp_path):
    """Creates the validator of a valid htpasswd source whose file does not
    exist.

    Tests that the configuration validates and the missing file is reported
    only when the validator is created.
    """
    source = PasswordDataSourceConfig(type="htpasswd", value=str(tmp_path / "x"))

    with raises(FileNotFoundError):
        create_validator_from_config(source)


def test_motion_capture_name_mapping():
    """Validates a motion capture configuration with rules that strip a prefix
    and reject names that do not match a regular expression, and applies them.

    Tests that the rules are applied in order, and that a rule without a type
    accepts every name.
    """
    config = MotionCaptureConfig.model_validate(
        {
            "frame_rate": 0,
            "mapping": {
                "rules": [
                    {"type": "strip_prefix", "value": "drone_"},
                    {"type": "regex", "value": "[0-9]+"},
                    {"value": "ignored"},
                ]
            },
        }
    )
    remap = NameRemapping.from_configuration(config.mapping)

    assert config.mapping.rules[2].type is NameRemappingRuleType.ACCEPT
    assert remap("drone_12abc") == "12"
    assert remap("other") == "other"


def test_motion_capture_form_offers_strip_prefix_for_new_rules():
    """Generates the JSON schema of the motion capture configuration.

    Tests that the form offers the strip prefix rule type for new rules, while
    a rule without a type in a file accepts every name.
    """
    schema = MotionCaptureConfig.model_json_schema()
    rule = schema["properties"]["mapping"]["properties"]["rules"]["items"]

    assert rule["properties"]["type"]["default"] == "strip_prefix"


def test_http_server_optional_settings():
    """Generates the JSON schema of the http_server configuration.

    Tests that the certificate files are optional strings without a default,
    and that the startup delay is hidden.
    """
    properties = HTTPServerConfig.model_json_schema()["properties"]

    for key in ("certfile", "keyfile"):
        assert properties[key]["type"] == "string"
        assert properties[key]["required"] is False
        assert "default" not in properties[key]
    assert "startup_delay" not in properties
    assert HTTPServerConfig.model_validate({"startup_delay": 2}).startup_delay == 2


def test_ssdp_label_default_follows_server_name(monkeypatch):
    """Generates the JSON schema of the ssdp configuration without a running
    server and with a server that has a name.

    Tests that the form offers the name of the running server as the default
    service name.
    """
    monkeypatch.setattr(ssdp_extension, "app", None)
    assert SSDPConfig.model_json_schema()["properties"]["label"]["default"] == ""

    fake_app = type("App", (), {"config": {"SERVER_NAME": "Skybrush at home"}})()
    monkeypatch.setattr(ssdp_extension, "app", fake_app)
    label = SSDPConfig.model_json_schema()["properties"]["label"]
    assert label["default"] == "Skybrush at home"
    assert label["required"] is False
