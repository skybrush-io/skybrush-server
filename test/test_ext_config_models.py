"""Tests of the Pydantic configuration models of the smaller extensions."""

from importlib import import_module
from typing import Any

from flockwave.ext.utils import get_json_schema_from_pydantic_model
from pydantic import BaseModel, ValidationError
from pytest import mark, raises

from flockwave.server.ext.auth_jwt import JWTAuthenticationConfig
from flockwave.server.ext.auto_shutdown import AutoShutdownConfig
from flockwave.server.ext.connection_limits import ConnectionLimitsConfig
from flockwave.server.ext.events.extension import (
    DEFAULT_COALESCING_DELAY,
    EventsConfig,
)
from flockwave.server.ext.fd import FDConfig
from flockwave.server.ext.frontend.extension import FrontendConfig
from flockwave.server.ext.rc import RCConfig
from flockwave.server.ext.timesync.config import TimeSyncConfig
from flockwave.server.ext.timesync.constants import (
    DEFAULT_OFFSET_LOG_THRESHOLD,
    DEFAULT_SOURCE_EXPIRY_THRESHOLD,
    DEFAULT_SYNC_THRESHOLD,
)
from flockwave.server.ext.unix import UnixDomainSocketConfig
from flockwave.server.ext.virtual_clocks import VirtualClocksConfig

PYDANTIC_EXTENSIONS = (
    "auth",
    "auth_jwt",
    "auto_shutdown",
    "connection_limits",
    "debug",
    "events",
    "fd",
    "frontend",
    "gps",
    "http",
    "insomnia",
    "kp_index",
    "location_from_uavs",
    "mavlink",
    "rc",
    "timesync",
    "unix",
    "virtual_clocks",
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
        (RCConfig, {"debug": False}),
        (FrontendConfig, {"path": "", "route": "/app"}),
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
