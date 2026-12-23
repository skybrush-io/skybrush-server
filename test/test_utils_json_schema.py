from pytest import mark, raises

from flockwave.server.utils.json_schema import (
    collapse_nullable_properties,
    enum_json_schema,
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


def test_collapse_nullable_properties():
    """Collapses a schema with a nullable string, a nullable nested object with
    its own list of required properties, a nullable property with an explicit
    default and a union that is not nullable.

    Tests that nullable properties become optional settings of their non-null
    type without a null default, explicit defaults are kept, other unions stay
    intact, and the input is not modified.
    """
    nested = {
        "type": "object",
        "properties": {"x": {"type": "number"}},
        "required": ["x"],
    }
    schema = {
        "type": "object",
        "properties": {
            "name": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "default": None,
                "title": "Name",
            },
            "point": {"anyOf": [nested, {"type": "null"}], "default": None},
            "size": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": 3},
            "either": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
        },
    }

    result = collapse_nullable_properties(schema)
    properties = result["properties"]

    assert properties["name"] == {"type": "string", "title": "Name", "required": False}
    assert properties["point"]["type"] == "object"
    assert properties["point"]["required"] is False
    assert properties["point"]["properties"] == {"x": {"type": "number"}}
    assert properties["size"] == {"type": "integer", "default": 3, "required": False}
    assert properties["either"] == schema["properties"]["either"]
    assert "anyOf" in schema["properties"]["name"]


def test_enum_json_schema_with_strings():
    """Creates the schema of a choice between strings, with extra keys and extra
    form options.

    Tests that the choices and their titles keep their order, the extra keys are
    added and the extra options are merged with the titles.
    """
    schema = enum_json_schema(
        {"b": "Bee", "a": "Ay"}, default="b", options={"grid_columns": 2}
    )

    assert schema == {
        "type": "string",
        "enum": ["b", "a"],
        "options": {"enum_titles": ["Bee", "Ay"], "grid_columns": 2},
        "default": "b",
    }


def test_enum_json_schema_with_integers():
    """Creates the schema of a choice between integers.

    Tests that the schema describes an integer.
    """
    schema = enum_json_schema({1: "One", 2: "Two"})

    assert schema["type"] == "integer"
    assert schema["enum"] == [1, 2]


@mark.parametrize("choices", [{1: "One", "two": "Two"}, {True: "Yes", False: "No"}])
def test_enum_json_schema_rejects_mixed_choices(choices):
    """Creates the schema of a choice between mixed values and between
    booleans.

    Tests that the function raises an error for both.
    """
    with raises(ValueError):
        enum_json_schema(choices)
