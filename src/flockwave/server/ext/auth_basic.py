"""Extension that implements basic username-password based authentication
for the Skybrush server.

The authentication messages themselves are easy to decipher if they are not
sent on an encrypted channel. Make sure that the channels provided by the
server are secure if you are using this extension for authentication.
"""

from __future__ import annotations

from base64 import b64decode
from collections.abc import Callable, Mapping
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema, model_validator
from trio import sleep_forever

from flockwave.server.ext.auth import AuthenticationExtensionAPI
from flockwave.server.model.authentication import (
    AuthenticationMethod,
    AuthenticationResult,
)
from flockwave.server.model.client import Client
from flockwave.server.utils.json_schema import (
    FormSchemaModel,
    enum_json_schema,
    omit_model_title_and_description,
)

if TYPE_CHECKING:
    from logging import Logger

    from flockwave.server.app import SkybrushServer

HashComparator = Callable[[str, str], bool]
"""Type specification for a function that compares a password with its hash."""

PasswordValidator = Callable[[str, str], bool]
"""Type specification for a password validator function."""


class PasswordDataSourceType(Enum):
    """Enumeration describing the possible password data sources that the
    extension supports.
    """

    HTPASSWD = ("htpasswd", "Apache htpasswd")
    SINGLE = ("single", "Username-password pair")

    description: str

    def __init__(self, id: str, description: str):
        self.id = id
        self.description = description


def _password_data_source_schema(schema: dict[str, Any]) -> None:
    omit_model_title_and_description(schema)
    schema["options"] = {"disable_properties": False}


class PasswordDataSourceConfig(BaseModel):
    """Configuration of a single password data source."""

    model_config = ConfigDict(json_schema_extra=_password_data_source_schema)

    type: Annotated[
        Literal["htpasswd", "single"],
        WithJsonSchema(
            enum_json_schema({e.id: e.description for e in PasswordDataSourceType})
        ),
    ] = Field(
        default="htpasswd",
        title="Type",
        description="Type of the data source",
    )
    """The type of the data source; one of the IDs in `PasswordDataSourceType`."""

    value: str = Field(
        title="Value",
        description=(
            "The data source itself. For Apache htpasswd files, this must be "
            "the path to the htpasswd file. For explicit username-password "
            "pairs, this must be the username and the password, separated by "
            "whitespace."
        ),
    )
    """The path of the htpasswd file, or the username and the password separated
    by whitespace.
    """

    @model_validator(mode="after")
    def _check_value(self) -> PasswordDataSourceConfig:
        if self.type == PasswordDataSourceType.SINGLE.id:
            if len(self.value.split(None, 1)) < 2:
                raise ValueError("Missing username or password in password data source")
        elif not self.value:
            raise ValueError(
                "No filename was specified for Apache htpasswd data source"
            )
        return self


class BasicAuthenticationConfig(FormSchemaModel):
    """Configuration model for the auth_basic extension."""

    sources: list[PasswordDataSourceConfig] = Field(
        default_factory=list,
        title="Password data sources",
        description=(
            "WARNING: do not use explicit username-password pairs as these "
            "are stored in plain text in the configuration file. Use another "
            "data source in production."
        ),
        json_schema_extra={"format": "table", "default": []},
    )


# ############################################################################


def create_dict_validator(
    passwords: Mapping[str, str], compare: HashComparator | None = None
) -> PasswordValidator:
    """Password validator factory that validates passwords from the given
    dictionary.

    Parameters:
        passwords: dictionary mapping usernames to the corresponding valid
            passwords or hashes
        compare: function that receives the password (as entered by the user)
            and its hash, and returns whether the password matches the hash.
            Defaults to strict equality

    Returns:
        an appropriate password validator function
    """

    def validator(username: str, password: str) -> bool:
        try:
            expected = passwords[username]
        except KeyError:
            return False
        return compare(password, expected) if compare else (password == expected)

    return validator


def create_htpasswd_validator(filename: Path | str) -> PasswordValidator:
    """Password validator factory that validates passwords using the given
    htpasswd file.

    Parameters:
        filename: the name of the file that contains the passwords, in htpasswd
            format

    Returns:
        an appropriate password validator function
    """
    from passlib.apache import HtpasswdFile

    ht = HtpasswdFile(str(filename))

    def validator(username: str, password: str) -> bool:
        ht.load_if_changed()
        try:
            # check_password() returns None if the username does not exist, but
            # we can only return True or False, hence the cast
            return bool(ht.check_password(username, password))
        except ValueError:
            # bcrypt rejects passwords longer than 72 bytes instead of
            # truncating them. Such a password cannot match a bcrypt hash.
            return False

    return validator


def create_single_validator(
    expected_username: str, expected_password: str
) -> PasswordValidator:
    """Password validator factory that accepts a single username-password
    pair only, given at construction time.

    Parameters:
        expected_username: the username to accept
        expected_password: the password to accept

    Returns:
        an appropriate password validator function
    """

    def validator(username: str, password: str) -> bool:
        return username == expected_username and password == expected_password

    return validator


def reject_all(username: str, password: str) -> bool:
    """Dummy password validator that rejects all username-password pairs."""
    return False


# ############################################################################


def create_validator_from_config(spec: PasswordDataSourceConfig) -> PasswordValidator:
    """Creates a PasswordValidator_ instance from its representation in the
    configuration object of the extension.

    Parameters:
        spec: the configuration of the password data source

    Returns:
        an appropriate PasswordValidator_ instance

    Raises:
        FileNotFoundError: when the password file is not found
    """
    if spec.type == PasswordDataSourceType.SINGLE.id:
        username, password = spec.value.split(None, 1)
        return create_single_validator(username, password)
    else:
        return create_htpasswd_validator(spec.value)


# ############################################################################


class BasicAuthentication(AuthenticationMethod):
    """Implementation of a basic username-password-based authentication method."""

    _validators: list[PasswordValidator]
    """List of registered password validators. The username-password pair is
    deemed valid if at least one of the validators accepts it.
    """

    def __init__(self):
        """Constructor."""
        self._validators = []

    def add_validator(self, validator: PasswordValidator) -> None:
        """Adds a new password validator to the list of registered password
        validators.
        """
        self._validators.append(validator)

    def authenticate(self, client: Client, data: str) -> AuthenticationResult:
        try:
            decoded = b64decode(data.encode("ascii")).decode("utf-8")
        except Exception:
            return AuthenticationResult.failure()

        user, sep, password = decoded.partition(":")

        if not user or not sep or not password:
            return AuthenticationResult.failure()
        if any(valid(user, password) for valid in self._validators):
            return AuthenticationResult.success(user)
        else:
            return AuthenticationResult.failure()

    @property
    def id(self):
        return "basic"


async def run(
    app: SkybrushServer, configuration: BasicAuthenticationConfig, logger: Logger
):
    auth = BasicAuthentication()

    for spec in configuration.sources:
        validator: PasswordValidator | None = None

        try:
            validator = create_validator_from_config(spec)
        except FileNotFoundError:
            logger.error(
                f"Password file not found: {spec.value!r}",
                extra={"telemetry": "ignore"},
            )
        except Exception:
            logger.exception("Unexpected error while creating password validator")

        if validator:
            auth.add_validator(validator)

    with app.import_api("auth", AuthenticationExtensionAPI).use(auth):
        await sleep_forever()


dependencies = ("auth",)
description = "Basic username-password based authentication"
schema = BasicAuthenticationConfig
