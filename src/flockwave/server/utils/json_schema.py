"""Utility functions related to JSON schemas."""

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaMode

__all__ = (
    "FormSchemaModel",
    "collapse_nullable_properties",
    "enum_json_schema",
    "inline_json_schema_refs",
    "omit_model_title_and_description",
)


_DEFS_PREFIX = "#/$defs/"


def enum_json_schema(choices: Mapping[str | int, str], **extra: Any) -> dict[str, Any]:
    """Returns the JSON schema of a configuration value that is one of the
    given choices, with a title for each choice in the configuration form.

    Wrap the result in `pydantic.WithJsonSchema` to use it for a field. Pydantic
    would describe enums with a reference to a definition, and it has no place
    for the titles of the choices.

    Args:
        choices: mapping from the allowed values to their titles, in the order
            of the configuration form. The values must be all strings or all
            integers.
        extra: additional keys to add to the schema. The ``options`` key is
            merged with the titles of the choices.

    Returns:
        the JSON schema of the value

    Raises:
        ValueError: if the values are neither all strings nor all integers
    """
    values = list(choices)
    if all(isinstance(value, str) for value in values):
        type = "string"
    elif all(
        isinstance(value, int) and not isinstance(value, bool) for value in values
    ):
        type = "integer"
    else:
        raise ValueError("Choices must be all strings or all integers")

    options = {"enum_titles": list(choices.values()), **extra.pop("options", {})}
    return {"type": type, "enum": values, "options": options, **extra}


def inline_json_schema_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Returns a copy of a JSON schema where each local reference is replaced
    with the definition that it points to.

    Pydantic places the schemas of nested models in ``$defs`` and refers to them
    with ``$ref``. The configuration forms of Skybrush clients do not resolve
    references, and they need every subschema inline. Keys next to a ``$ref``
    take precedence over the keys of the definition.

    Args:
        schema: the schema to process; it is not modified

    Returns:
        a new schema without ``$ref`` and ``$defs`` keys

    Raises:
        ValueError: if the schema contains a reference that does not point into
            ``$defs``, or a definition that refers to itself
    """
    defs: dict[str, Any] = schema.get("$defs", {})

    def resolve(node: Any, active: frozenset[str]) -> Any:
        if isinstance(node, list):
            return [resolve(item, active) for item in node]

        if not isinstance(node, dict):
            return node

        ref = node.get("$ref")
        if ref is None:
            return {
                key: resolve(value, active)
                for key, value in node.items()
                if key != "$defs"
            }

        if not isinstance(ref, str) or not ref.startswith(_DEFS_PREFIX):
            raise ValueError(f"Unsupported reference in JSON schema: {ref!r}")

        name = ref[len(_DEFS_PREFIX) :]
        if name in active:
            raise ValueError(f"Recursive definition in JSON schema: {name!r}")

        target = resolve(defs[name], active | {name})
        overrides = {
            key: resolve(value, active) for key, value in node.items() if key != "$ref"
        }
        return {**target, **overrides}

    return resolve(schema, frozenset())


def omit_model_title_and_description(schema: dict[str, Any], *args: Any) -> None:
    """Removes the title and the description from the JSON schema of a Pydantic
    model.

    Pydantic uses the name and the docstring of the model class as the title and
    the description of its schema. Both are meant for developers. Use this
    function as the ``json_schema_extra`` setting of nested configuration models
    and let the fields that contain them provide the user-facing title.

    Args:
        schema: the schema to modify in place
        args: additional arguments passed by Pydantic; ignored
    """
    schema.pop("title", None)
    schema.pop("description", None)


def collapse_nullable_properties(schema: dict[str, Any]) -> dict[str, Any]:
    """Returns a copy of a JSON schema where each nullable object property is
    replaced with its non-null variant and marked as optional.

    Pydantic describes a field of type ``X | None`` with
    ``anyOf: [X, {"type": "null"}]``. The configuration forms of Skybrush
    clients do not handle unions. They show properties marked with
    ``required: false`` as settings that the user can switch on and off, and
    a switched-off setting is left out of the configuration. This function
    rewrites nullable properties in that style. It also removes ``null``
    defaults, which the widgets of the form cannot show.

    Args:
        schema: the schema to process; it is not modified

    Returns:
        a new schema where no object property is a nullable union
    """

    def collapse_property(node: Any) -> Any:
        node = collapse(node)
        variants = node.get("anyOf") if isinstance(node, dict) else None
        if not isinstance(variants, list) or len(variants) != 2:
            return node

        non_null = [variant for variant in variants if variant != {"type": "null"}]
        if len(non_null) != 1:
            return node

        result = {
            **non_null[0],
            **{key: value for key, value in node.items() if key != "anyOf"},
        }
        if "default" in result and result["default"] is None:
            del result["default"]

        # A list here is the JSON Schema "required" keyword of a nested object.
        # The forms use a boolean flag in the same place, and they treat every
        # property of an object as required unless it is marked otherwise.
        if not isinstance(result.get("required"), bool):
            result["required"] = False
        return result

    def collapse(node: Any) -> Any:
        if isinstance(node, list):
            return [collapse(item) for item in node]

        if not isinstance(node, dict):
            return node

        result = {}
        for key, value in node.items():
            if key == "properties" and isinstance(value, dict):
                result[key] = {
                    name: collapse_property(prop) for name, prop in value.items()
                }
            else:
                result[key] = collapse(value)
        return result

    return collapse(schema)


class FormSchemaModel(BaseModel):
    """Base class of configuration models whose JSON schema is shown in the
    configuration forms of Skybrush clients.

    The JSON schema of the model contains every subschema inline (see
    `inline_json_schema_refs()`), and its nullable properties are optional
    settings without a ``null`` default (see `collapse_nullable_properties()`).
    Use it as the root model of configurations with nested models or optional
    fields.
    """

    @classmethod
    def model_json_schema(
        cls,
        by_alias: bool | None = None,
        ref_template: str = "#/$defs/{model}",
        schema_generator: type[GenerateJsonSchema] = GenerateJsonSchema,
        mode: JsonSchemaMode = "validation",
        *,
        union_format: Literal["any_of", "primitive_type_array"] = "any_of",
    ) -> dict[str, Any]:
        schema = super().model_json_schema(
            by_alias=by_alias,
            ref_template=ref_template,
            schema_generator=schema_generator,
            mode=mode,
            union_format=union_format,
        )
        return collapse_nullable_properties(inline_json_schema_refs(schema))
