from __future__ import annotations

from base64 import b64decode
from collections.abc import Callable
from re import match, sub
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    WithJsonSchema,
    field_validator,
)
from wrapt import ObjectProxy

from flockwave.server.utils.json_schema import omit_model_title_and_description

from .errors import InvalidSigningKeyError

if TYPE_CHECKING:
    from flockwave.protocols.mavlink.types import (
        MAVLinkSigningInterface,
        MinimalMAVLinkInterface,
    )

__all__ = ("MAVLinkSigningConfiguration", "SignatureTimestampSynchronizer")


def parse_signing_key(spec: str | bytes) -> bytes:
    """Parses a MAVLink signing key.

    Args:
        spec: the key as raw bytes, or as a hexadecimal or base64-encoded string.
            Spaces, dashes and colons are ignored in strings.

    Returns:
        the key as a bytes object of length 32

    Raises:
        InvalidSigningKeyError: if the key cannot be decoded or it does not
            have the right length
    """
    if isinstance(spec, bytes):
        key = spec
    else:
        stripped = sub("[- :]", "", spec.strip())
        try:
            if len(stripped) == 64 and match("^[0-9a-fA-F]*$", stripped):
                key = bytes.fromhex(stripped)
            else:
                key = b64decode(stripped)
        except Exception:
            raise InvalidSigningKeyError(
                f"Signing key {spec!r} is not a valid base64-encoded or "
                f"hexadecimal string"
            ) from None

    if len(key) != 32:
        raise InvalidSigningKeyError(
            f"MAVLink signing keys must be 32 bytes long, got {len(key)}"
        )

    return key


class MAVLinkSigningConfiguration(BaseModel):
    """Configuration of MAVLink signing on a single MAVLink network."""

    model_config = ConfigDict(
        frozen=True, json_schema_extra=omit_model_title_and_description
    )

    enabled: bool = Field(
        default=False,
        title="Enable MAVLink message signing",
        json_schema_extra={"format": "checkbox", "propertyOrder": -1000},
    )
    """Whether signing is enabled in general."""

    key: Annotated[bytes, WithJsonSchema({"type": "string"})] = Field(
        default=b"",
        title="Signing key",
        description=(
            "The key must be exactly 32 bytes long. It can be provided in "
            "hexadecimal format or as a base64-encoded string, which is "
            "identical to the format being used in Mission Planner."
        ),
        json_schema_extra={"propertyOrder": -500},
    )
    """Signing key; a bytes object of length 32 if signing is enabled, an empty
    bytes object otherwise.
    """

    sign_outbound: bool = Field(
        default=True,
        title="Sign outbound MAVLink messages if signing is enabled",
        json_schema_extra={"format": "checkbox"},
    )
    """Whether to sign outbound MAVLink messages."""

    allow_unsigned: bool = Field(
        default=False,
        title="Accept unsigned incoming messages",
        json_schema_extra={"format": "checkbox"},
    )
    """Whether to accept unsigned incoming MAVLink messages."""

    DISABLED: ClassVar[MAVLinkSigningConfiguration]
    """Special instance to denote the case when MAVLink signing is disabled."""

    @field_validator("key", mode="before")
    @classmethod
    def _parse_key(cls, value: Any, info: ValidationInfo) -> Any:
        # The key matters only when signing is enabled. An invalid key of a
        # disabled configuration is replaced with an empty key.
        if not isinstance(value, str | bytes):
            return value

        if info.data.get("enabled"):
            return parse_signing_key(value)

        try:
            return parse_signing_key(value)
        except InvalidSigningKeyError:
            return b""


MAVLinkSigningConfiguration.DISABLED = MAVLinkSigningConfiguration()


class SignatureTimestampSynchronizer:
    """Helper object to synchronize MAVLink signing timestamps between
    multiple MAVLinkSigning_ objects.

    This object keeps track of a common timestamp that is only ever allowed to
    move forward. MAVLinkSigning_ objects can be wrapped by a special-purpose
    object proxy instance that overrides the `timestamp` property with a getter
    and setter that returns and updates the common timestamp instead of the
    individual timestamp of the MAVLinkSigning_ object.
    """

    _timestamp: int
    """Common timestamp for each of the MAVLinkSigning_ objects wrapped by
    this synchronizer instance.
    """

    class TimestampProxy(ObjectProxy):
        def __init__(
            self,
            wrapped: MAVLinkSigningInterface,
            getter: Callable[[], int],
            updater: Callable[[int], None],
        ):
            self._self_getter = getter
            self._self_updater = updater
            super().__init__(wrapped)

        @property
        def timestamp(self) -> int:
            return self._self_getter()

        @timestamp.setter
        def timestamp(self, value: int) -> None:
            return self._self_updater(value)

    def __init__(self, initial: int = 0):
        """Constructor.

        Arguments:
            initial: the initial timestamp to use by the synchronizer
        """
        self._timestamp = initial

    def _get_timestamp(self) -> int:
        """Returns the timestamp in this object."""
        return self._timestamp

    def _update_timestamp(self, value: int) -> None:
        """Updates the timestamp in this object if it is smaller than the given
        value. Leaves the timestamp intact otherwise.
        """
        if self._timestamp < value:
            self._timestamp = value

    @property
    def timestamp(self) -> int:
        return self._get_timestamp()

    def patch(self, mavlink: MinimalMAVLinkInterface) -> None:
        """Patches a MAVLink object to use a synchronized signature timestamp."""
        mavlink.signing = self.wrap(mavlink.signing)

    def wrap(self, signing_state: MAVLinkSigningInterface) -> MAVLinkSigningInterface:
        """Wraps an existing MAVLinkSigning_ object with an object proxy that
        overrides the timestamp to correspond to the common timestamp in this
        timestamp synchronizer class.
        """
        self._update_timestamp(signing_state.timestamp)
        proxy = self.TimestampProxy(
            signing_state, self._get_timestamp, self._update_timestamp
        )
        return cast("MAVLinkSigningInterface", proxy)
