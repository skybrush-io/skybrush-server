"""Configuration model of the `virtual_uavs` extension."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    WithJsonSchema,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from flockwave.server.utils.json_schema import (
    FormSchemaModel,
    enum_json_schema,
    omit_model_title_and_description,
)

from .placement import place_drones

__all__ = ("TakeoffAreaConfig", "VirtualUAVsConfig", "WindConfig")


class WindConfig(BaseModel):
    """Configuration of the simulated wind reported by the virtual UAVs."""

    model_config = ConfigDict(json_schema_extra=omit_model_title_and_description)

    enabled: bool = Field(
        default=True,
        title="Report wind estimate",
        description="Whether the virtual UAVs report a wind estimate",
        json_schema_extra={"format": "checkbox", "propertyOrder": 1},
    )

    speed: float = Field(
        default=4,
        ge=0,
        title="Mean speed",
        description="Mean horizontal wind speed, in m/s",
        json_schema_extra={"propertyOrder": 2},
    )

    direction: float = Field(
        default=270,
        ge=0,
        le=360,
        title="Mean direction",
        description=(
            "Mean direction where the wind blows from, in degrees, clockwise from North"
        ),
        json_schema_extra={"propertyOrder": 3},
    )


def _expand_short_wind_form(value: Any) -> Any:
    """Converts the short form of the wind configuration to the full form.

    ``true`` and ``false`` turn the wind on or off with the default settings;
    ``null`` turns it off.
    """
    if value is None:
        return {"enabled": False}
    if isinstance(value, bool):
        return {"enabled": value}
    return value


TakeoffAreaType = Literal["circle", "line", "grid", "explicit"]
"""Type of the drone placement shapes. The configuration form does not offer
``explicit``; it needs a coordinate list that the form does not show.
"""


class TakeoffAreaConfig(BaseModel):
    """Configuration of the area where the virtual UAVs are placed."""

    model_config = ConfigDict(json_schema_extra=omit_model_title_and_description)

    spacing: Annotated[
        float | tuple[float, float], WithJsonSchema({"type": "number"})
    ] = Field(
        default=5,
        title="Spacing",
        description="The spacing to use between virtual drones, in meters",
    )
    """Distance between neighbouring drones, in meters. Grids also accept a
    separate spacing for the two axes; the configuration form does not show it.
    """

    type: Annotated[
        TakeoffAreaType,
        WithJsonSchema(
            enum_json_schema(
                {
                    "circle": "Place drones along a circle",
                    "line": "Place drones along a line",
                    "grid": "Place drones in a grid",
                }
            )
        ),
    ] = Field(
        default="grid",
        title="Type",
        description="Type of drone placement shape",
    )
    """The shape of the takeoff area."""

    radius: SkipJsonSchema[float | None] = None
    """Radius of a circle, in meters; ``None`` derives it from the spacing."""

    rows: SkipJsonSchema[int | None] = None
    """Number of rows in a grid; ``None`` chooses it automatically."""

    coordinates: SkipJsonSchema[list[list[float]] | None] = None
    """Flat Earth coordinates of the drones for the ``explicit`` shape."""

    @model_validator(mode="after")
    def _check_settings_match_type(self) -> TakeoffAreaConfig:
        allowed = {
            "circle": {"spacing", "radius"},
            "line": {"spacing"},
            "grid": {"spacing", "rows"},
            "explicit": {"coordinates"},
        }[self.type]
        extra = (self.model_fields_set - {"type"}) - allowed
        if extra:
            names = ", ".join(sorted(extra))
            raise ValueError(f"Takeoff areas of type {self.type!r} do not use {names}")

        if self.type == "explicit" and self.coordinates is None:
            raise ValueError("Takeoff areas of type 'explicit' need coordinates")

        if isinstance(self.spacing, tuple) and self.type != "grid":
            raise ValueError("Only grids accept a separate spacing for each axis")

        return self

    def get_placement_arguments(self) -> dict[str, Any]:
        """Returns the keyword arguments of `place_drones()` for this takeoff
        area.
        """
        if self.type == "explicit":
            return {"type": self.type, "coordinates": self.coordinates}

        result: dict[str, Any] = {"type": self.type, "spacing": self.spacing}
        if self.type == "circle" and self.radius is not None:
            result["radius"] = self.radius
        if self.type == "grid" and self.rows is not None:
            result["rows"] = self.rows
        return result


class VirtualUAVsConfig(FormSchemaModel):
    """Configuration model for the virtual_uavs extension."""

    add_noise: bool = Field(
        default=False,
        title="Add noise",
        description=(
            "Whether to add stochasticity to positions and headings of virtual UAVs"
        ),
        json_schema_extra={"format": "checkbox", "propertyOrder": 1000},
    )

    arm_after_boot: bool = Field(
        default=True,
        title="Arm after boot",
        description="Whether to arm virtual UAVs after boot automatically",
        json_schema_extra={"format": "checkbox", "propertyOrder": 1000},
    )

    battery_auto_recharging: bool = Field(
        default=True,
        title="Batteries recharge automatically",
        description=(
            "Whether to recharge simulated batteries automatically when their "
            "voltage falls below the typical minimum voltage"
        ),
        json_schema_extra={"format": "checkbox", "propertyOrder": 1000},
    )

    count: int = Field(
        default=5,
        ge=0,
        title="Count",
        description="The number of virtual UAVs to generate",
    )

    delay: float = Field(
        default=0.2,
        ge=0,
        title="Delay",
        description=(
            "Number of seconds that must pass between two consecutive simulated "
            "status updates to the UAVs"
        ),
    )

    id_format: str = Field(
        default="{0}",
        title="ID format",
        description=(
            "Python format string that determines the format of the IDs of the "
            "drones created by this extension"
        ),
    )

    orientation: float = Field(
        default=59,
        title="Orientation",
        description=(
            "Orientation of the virtual UAVs on the ground, in degrees relative "
            "to North"
        ),
    )

    origin: Annotated[
        list[float],
        Field(min_length=2, max_length=3),
        WithJsonSchema(
            {
                "type": "array",
                "format": "table",
                "minItems": 3,
                "maxItems": 3,
                "items": {"type": "number"},
            }
        ),
    ] = Field(
        default_factory=lambda: [18.915125, 47.486305, 215],
        title="Origin",
        description=(
            "Origin (longitude, latitude, altitude AMSL in meters) around which "
            "virtual UAVs are placed on the map"
        ),
        json_schema_extra={"default": [18.915125, 47.486305, 215]},
    )
    """Longitude, latitude and the optional altitude above mean sea level, in
    meters. The configuration form always asks for the altitude.
    """

    takeoff_area: TakeoffAreaConfig = Field(
        default_factory=TakeoffAreaConfig,
        title="Takeoff Area",
        description="Definition of the takeoff area for virtual UAV placement",
    )

    use_battery_percentages: bool = Field(
        default=True,
        title="Show battery percentages",
        description=(
            "Whether the simulated batteries provide information about their "
            "charge percentage. Voltages are always provided."
        ),
        json_schema_extra={"format": "checkbox", "propertyOrder": 1000},
    )

    wind: Annotated[WindConfig, BeforeValidator(_expand_short_wind_form)] = Field(
        default_factory=WindConfig,
        title="Wind",
        description=(
            "Simulated wind estimate reported by the virtual UAVs. The speed "
            "and the direction change randomly around the given mean values."
        ),
    )
    """The simulated wind. The configuration file may also use ``true``,
    ``false`` or ``null`` as a short form.
    """

    type: SkipJsonSchema[Literal["neu", "nwu", "ned", "nwd"]] = "nwu"
    """Axis orientation of the flat Earth coordinate system of the takeoff area.
    The configuration form does not show it.
    """

    @model_validator(mode="before")
    @classmethod
    def _reject_removed_keys(cls, data: Any) -> Any:
        if isinstance(data, dict) and "center" in data:
            raise ValueError(
                "The 'center' key is not supported any more; use 'origin' instead"
            )
        return data

    @model_validator(mode="after")
    def _check_placement(self) -> VirtualUAVsConfig:
        # The placement functions check the remaining constraints, e.g., the
        # number of explicit coordinates or the sign of the radius
        try:
            place_drones(self.count, **self.takeoff_area.get_placement_arguments())
        except (RuntimeError, ValueError) as ex:
            raise ValueError(f"Invalid takeoff area: {ex}") from None
        return self
