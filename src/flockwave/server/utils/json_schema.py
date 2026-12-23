"""Utility functions related to JSON schemas."""

from typing import Any

__all__ = ("inline_json_schema_refs", "omit_model_title_and_description")


_DEFS_PREFIX = "#/$defs/"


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
