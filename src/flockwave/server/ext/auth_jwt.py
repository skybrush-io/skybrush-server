"""Extension that implements JWT token based authentication for the Skybrush
server.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Annotated, Any

from jwt import decode
from jwt.exceptions import (
    ExpiredSignatureError,
    InvalidAudienceError,
    InvalidIssuedAtError,
    InvalidIssuerError,
    InvalidTokenError,
)
from pydantic import BaseModel, BeforeValidator, Field, WithJsonSchema
from trio import sleep_forever

from flockwave.server.ext.auth import AuthenticationExtensionAPI
from flockwave.server.model.authentication import (
    AuthenticationMethod,
    AuthenticationResult,
)
from flockwave.server.model.client import Client

if TYPE_CHECKING:
    from flockwave.server.app import SkybrushServer


class JWTAuthentication(AuthenticationMethod):
    def __init__(
        self,
        algorithms: list[str],
        secret: str,
        issuer: str | Sequence[str] | None = None,
        audience: str | Sequence[str] | None = None,
    ):
        """Constructor.

        Parameters:
            secret: the shared secret to use with HMAC-SHA based algorithms.
            algorithms: the list of JWT algorithms that will be accepted. Must
                be specified explicitly.
            issuer: the issuer that we expect in valid JWT tokens. You may
                specify multiple issuers in a list. `None` means that no
                validation will be performed on the issuer of the token
            audience: the audience that we expect in valid JWT tokens. You may
                specify multiple audiences in a list. `None` means that only
                tokens without an audience are accepted.
        """
        self._algorithms = algorithms
        self._audience = audience
        self._issuer = issuer
        self._secret = secret

    @property
    def id(self):
        return "jwt"

    def authenticate(self, client: Client, data: str) -> AuthenticationResult:
        try:
            decoded = decode(
                data,
                self._secret,
                issuer=self._issuer,
                algorithms=self._algorithms,
                audience=self._audience,
            )
        except ExpiredSignatureError:
            return AuthenticationResult.failure(reason="JWT token expired")
        except InvalidAudienceError:
            return AuthenticationResult.failure(
                reason="JWT token audience does not match the expected one(s)"
            )
        except InvalidIssuedAtError:
            return AuthenticationResult.failure(
                reason="Invalid issue date in JWT token"
            )
        except InvalidIssuerError:
            return AuthenticationResult.failure(
                reason="JWT token issuer does not match the expected one(s)"
            )
        except InvalidTokenError:
            return AuthenticationResult.failure(reason="Invalid JWT token")

        username = decoded.get("sub")
        if not username:
            return AuthenticationResult.failure("No subject in JWT token")

        return AuthenticationResult.success(username)


def _to_optional_string_list(value: Any) -> Any:
    """Wraps a single string into a list and turns an empty list into ``None``.
    Other values are left intact.
    """
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and not value:
        return None
    return value


_OptionalStringList = Annotated[
    list[str] | None,
    BeforeValidator(_to_optional_string_list),
    WithJsonSchema({"type": "array", "format": "table", "items": {"type": "string"}}),
]
"""Type of a configuration value that accepts a string, a list of strings or
``None``. Empty lists mean the same as ``None``.
"""


class JWTAuthenticationConfig(BaseModel):
    """Configuration model for the auth_jwt extension."""

    secret: str = Field(
        title="Shared secret",
        description="Shared secret of the HMAC-SHA256 signatures of the tokens.",
        json_schema_extra={"format": "password"},
    )

    issuer: _OptionalStringList = Field(
        default=None,
        title="Accepted issuers",
        description=(
            "Issuers that the tokens must come from. Leave it empty to accept "
            "any issuer."
        ),
        json_schema_extra={"required": False, "default": []},
    )

    audience: _OptionalStringList = Field(
        default=None,
        title="Accepted audiences",
        description=(
            "Audiences that the tokens must be issued for. Leave it empty to "
            "accept tokens without an audience only."
        ),
        json_schema_extra={"required": False, "default": []},
    )


async def run(app: SkybrushServer, configuration: JWTAuthenticationConfig):
    auth = JWTAuthentication(
        ["HS256"],
        configuration.secret,
        audience=configuration.audience,
        issuer=configuration.issuer,
    )
    with app.import_api("auth", AuthenticationExtensionAPI).use(auth):
        await sleep_forever()


dependencies = ("auth",)
schema = JWTAuthenticationConfig
