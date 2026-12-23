"""Configuration model of the `motion_capture` extension."""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema, model_validator

from flockwave.server.utils.json_schema import (
    FormSchemaModel,
    enum_json_schema,
    omit_model_title_and_description,
)

from .mapping import NameRemappingRuleType

__all__ = ("MotionCaptureConfig", "NameMappingConfig", "NameRemappingRuleConfig")


class NameRemappingRuleConfig(BaseModel):
    """Configuration of a single name remapping rule."""

    model_config = ConfigDict(json_schema_extra=omit_model_title_and_description)

    type: Annotated[
        NameRemappingRuleType,
        WithJsonSchema(
            enum_json_schema(
                {
                    NameRemappingRuleType.ACCEPT.value: "Accept",
                    NameRemappingRuleType.REJECT.value: "Reject",
                    NameRemappingRuleType.STRIP_PREFIX.value: "Strip prefix",
                    NameRemappingRuleType.STRIP_SUFFIX.value: "Strip suffix",
                    NameRemappingRuleType.REGEX.value: "Regex match",
                }
            )
        ),
    ] = Field(
        default=NameRemappingRuleType.ACCEPT,
        title="Type",
        # The configuration form offers a different rule type for new rows
        # than the one assumed when the type is missing from a file
        json_schema_extra={"default": "strip_prefix", "propertyOrder": 0},
    )
    """The type of the rule."""

    value: str = Field(
        default="",
        title="Value",
        json_schema_extra={"propertyOrder": 1000},
    )
    """The prefix or suffix to strip, or the regular expression to match."""

    @model_validator(mode="after")
    def _check_regex(self) -> NameRemappingRuleConfig:
        if self.type is NameRemappingRuleType.REGEX:
            try:
                re.compile(self.value)
            except re.error as ex:
                raise ValueError(f"Invalid regular expression: {ex}") from None
        return self


class NameMappingConfig(BaseModel):
    """Configuration of the mapping from rigid body names to UAV IDs."""

    model_config = ConfigDict(json_schema_extra=omit_model_title_and_description)

    rules: list[NameRemappingRuleConfig] = Field(
        default_factory=list,
        title="Rules",
        json_schema_extra={"format": "table"},
    )
    """The rules to apply to each name, in order."""


class MotionCaptureConfig(FormSchemaModel):
    """Configuration model for the motion_capture extension."""

    frame_rate: float = Field(
        default=10,
        title="Frame rate limit",
        description=(
            "Maximum number of frames that should be forwarded to UAV drivers. "
            "Zero or negative numbers mean no frame limit; otherwise, the "
            "extension ensures that UAV drivers do not receive position and "
            "attitude information more frequently than this threshold."
        ),
    )

    mapping: NameMappingConfig = Field(
        default_factory=NameMappingConfig,
        title="Name mapping",
        description=(
            "Describe how the names of the rigid bodies from mocap systems "
            "should be mapped to UAV IDs in Skybrush. Any name that passes all "
            "rules will be accepted; use an explicit rejection rule if needed."
        ),
    )
