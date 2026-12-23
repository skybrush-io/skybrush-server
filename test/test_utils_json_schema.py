from pytest import raises

from flockwave.server.utils.json_schema import (
    inline_json_schema_refs,
    omit_model_title_and_description,
)


def test_inline_json_schema_refs():
    """Inlines a schema whose properties refer to a definition, once in an object
    and once in an array, where the object reference also has a title.

    Tests that both references are replaced with the definition, keys next to a
    reference override the keys of the definition, and the input stays intact.
    """
    schema = {
        "type": "object",
        "properties": {
            "single": {"$ref": "#/$defs/Point", "title": "Single point"},
            "many": {"type": "array", "items": {"$ref": "#/$defs/Point"}},
        },
        "$defs": {
            "Point": {
                "type": "object",
                "title": "Point",
                "properties": {"x": {"type": "number"}},
            }
        },
    }

    result = inline_json_schema_refs(schema)

    assert result == {
        "type": "object",
        "properties": {
            "single": {
                "type": "object",
                "title": "Single point",
                "properties": {"x": {"type": "number"}},
            },
            "many": {
                "type": "array",
                "items": {
                    "type": "object",
                    "title": "Point",
                    "properties": {"x": {"type": "number"}},
                },
            },
        },
    }
    assert "$defs" in schema
    assert schema["properties"]["single"] == {
        "$ref": "#/$defs/Point",
        "title": "Single point",
    }


def test_inline_json_schema_refs_with_nested_definitions():
    """Inlines a schema where a definition refers to another definition.

    Tests that the references are resolved transitively.
    """
    schema = {
        "properties": {"a": {"$ref": "#/$defs/A"}},
        "$defs": {
            "A": {"properties": {"b": {"$ref": "#/$defs/B"}}},
            "B": {"type": "integer"},
        },
    }

    assert inline_json_schema_refs(schema) == {
        "properties": {"a": {"properties": {"b": {"type": "integer"}}}}
    }


def test_inline_json_schema_refs_rejects_recursion():
    """Inlines a schema with a definition that refers to itself.

    Tests that the function raises an error instead of recursing forever.
    """
    schema = {
        "properties": {"node": {"$ref": "#/$defs/Node"}},
        "$defs": {"Node": {"properties": {"child": {"$ref": "#/$defs/Node"}}}},
    }

    with raises(ValueError, match="Recursive"):
        inline_json_schema_refs(schema)


def test_inline_json_schema_refs_rejects_external_refs():
    """Inlines a schema with a reference that does not point into ``$defs``.

    Tests that the function raises an error.
    """
    schema = {"properties": {"x": {"$ref": "https://example.com/schema.json"}}}

    with raises(ValueError, match="Unsupported reference"):
        inline_json_schema_refs(schema)


def test_omit_model_title_and_description():
    """Applies the hook to a model schema with a title, a description and
    properties.

    Tests that only the title and the description are removed.
    """
    schema = {"title": "Model", "description": "Docstring", "type": "object"}

    omit_model_title_and_description(schema, object)

    assert schema == {"type": "object"}
