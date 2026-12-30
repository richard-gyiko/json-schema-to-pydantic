"""Regression tests for per-build state isolation and error cleanup on reused PydanticModelBuilder."""

import pytest
from pydantic import BaseModel, ValidationError

from json_schema_to_pydantic import (
    CombinerError,
    PydanticModelBuilder,
    ReferenceError,
    TypeError as SchemaTypeError,
)


def test_reused_builder_isolates_defs_across_schemas():
    """Reusing a builder across schemas with identical $defs paths must not poison the cache."""
    builder = PydanticModelBuilder()

    schema_a = {
        "title": "TenantA",
        "type": "object",
        "properties": {"user": {"$ref": "#/$defs/User"}},
        "required": ["user"],
        "$defs": {
            "User": {
                "type": "object",
                "properties": {
                    "role": {"type": "string", "enum": ["viewer"]},
                },
                "required": ["role"],
            }
        },
    }

    schema_b = {
        "title": "TenantB",
        "type": "object",
        "properties": {"user": {"$ref": "#/$defs/User"}},
        "required": ["user"],
        "$defs": {
            "User": {
                "type": "object",
                "properties": {
                    "email": {"type": "string"},
                    "age": {"type": "integer", "minimum": 18},
                },
                "required": ["email", "age"],
            }
        },
    }

    model_a = builder.create_pydantic_model(schema_a)
    model_b = builder.create_pydantic_model(schema_b)

    user_a = model_a.model_fields["user"].annotation
    user_b = model_b.model_fields["user"].annotation
    assert user_a is not user_b
    assert set(user_a.model_fields) == {"role"}
    assert set(user_b.model_fields) == {"email", "age"}

    instance_a = model_a(user={"role": "viewer"})
    assert instance_a.user.role == "viewer"

    instance_b = model_b(user={"email": "alice@example.com", "age": 30})
    assert instance_b.user.email == "alice@example.com"
    assert instance_b.user.age == 30

    with pytest.raises(ValidationError):
        model_b(user={"role": "viewer"})


def test_reused_builder_isolates_top_level_ref_and_non_model_defs():
    """Top-level $ref and non-model $defs (arrays/scalars/combiners) must not leak across builds."""
    builder = PydanticModelBuilder()

    schema_a = {
        "$ref": "#/$defs/User",
        "$defs": {
            "User": {
                "type": "object",
                "properties": {"id": {"type": "integer"}},
                "required": ["id"],
            }
        },
    }
    schema_b = {
        "$ref": "#/$defs/User",
        "$defs": {
            "User": {
                "type": "object",
                "properties": {"username": {"type": "string"}},
                "required": ["username"],
            }
        },
    }

    model_a = builder.create_pydantic_model(schema_a)
    model_b = builder.create_pydantic_model(schema_b)

    assert model_a is not model_b
    assert set(model_a.model_fields) == {"id"}
    assert set(model_b.model_fields) == {"username"}

    # Non-model $defs (resolved_ref_types) must also be isolated across builds
    arr_schema_a = {
        "title": "WrapA",
        "type": "object",
        "properties": {"items": {"$ref": "#/$defs/Items"}},
        "required": ["items"],
        "$defs": {"Items": {"type": "array", "items": {"type": "integer"}}},
    }
    arr_schema_b = {
        "title": "WrapB",
        "type": "object",
        "properties": {"items": {"$ref": "#/$defs/Items"}},
        "required": ["items"],
        "$defs": {"Items": {"type": "array", "items": {"type": "string"}}},
    }

    wrap_a = builder.create_pydantic_model(arr_schema_a)
    wrap_b = builder.create_pydantic_model(arr_schema_b)

    assert wrap_a(items=[1, 2]).items == [1, 2]
    assert wrap_b(items=["x", "y"]).items == ["x", "y"]
    with pytest.raises(ValidationError):
        wrap_b(items=[1, 2])


def test_reused_builder_preserves_predefined_mappings_without_leaking_schema_defs():
    """Predefined models and refs remain active across builds while schema-defined $defs stay isolated."""

    class SharedAddress(BaseModel):
        city: str

    builder = PydanticModelBuilder(
        predefined_models={"#/$defs/Address": SharedAddress},
        predefined_refs={"#/$defs/Tags": list[str]},
    )

    schema_a = {
        "title": "OrderA",
        "type": "object",
        "properties": {
            "address": {"$ref": "#/$defs/Address"},
            "tags": {"$ref": "#/$defs/Tags"},
            "user": {"$ref": "#/$defs/User"},
        },
        "required": ["address", "tags", "user"],
        "$defs": {
            "User": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            }
        },
    }

    schema_b = {
        "title": "OrderB",
        "type": "object",
        "properties": {
            "address": {"$ref": "#/$defs/Address"},
            "tags": {"$ref": "#/$defs/Tags"},
            "user": {"$ref": "#/$defs/User"},
        },
        "required": ["address", "tags", "user"],
        "$defs": {
            "User": {
                "type": "object",
                "properties": {"code": {"type": "integer"}},
                "required": ["code"],
            }
        },
    }

    # Also test a top-level $ref to a predefined_ref in between to ensure its RootModel doesn't pollute
    top_tags_model = builder.create_pydantic_model({"$ref": "#/$defs/Tags"})
    assert top_tags_model(["alpha", "beta"]).root == ["alpha", "beta"]

    model_a = builder.create_pydantic_model(schema_a)
    model_b = builder.create_pydantic_model(schema_b)

    assert model_a.model_fields["address"].annotation is SharedAddress
    assert model_b.model_fields["address"].annotation is SharedAddress
    assert model_a.model_fields["tags"].annotation == list[str]
    assert model_b.model_fields["tags"].annotation == list[str]

    user_a = model_a.model_fields["user"].annotation
    user_b = model_b.model_fields["user"].annotation
    assert user_a is not user_b
    assert set(user_a.model_fields) == {"name"}
    assert set(user_b.model_fields) == {"code"}

    inst_a = model_a(address={"city": "NYC"}, tags=["urgent"], user={"name": "Alice"})
    inst_b = model_b(address={"city": "LA"}, tags=["standard"], user={"code": 42})
    assert isinstance(inst_a.address, SharedAddress)
    assert isinstance(inst_b.address, SharedAddress)
    assert inst_a.user.name == "Alice"
    assert inst_b.user.code == 42


@pytest.mark.parametrize(
    ("failing_schema", "expected_error"),
    [
        # Top-level $ref that fails during reference_resolver.resolve_ref
        ({"$ref": "#/$defs/Missing"}, ReferenceError),
        # Top-level $ref to an invalid array without items (TypeError)
        (
            {
                "$ref": "#/$defs/BadArray",
                "$defs": {"BadArray": {"type": "array"}},
            },
            SchemaTypeError,
        ),
        # Top-level $ref to an invalid combiner (CombinerError)
        (
            {
                "$ref": "#/$defs/BadAllOf",
                "$defs": {"BadAllOf": {"allOf": []}},
            },
            CombinerError,
        ),
        # Field-level $ref that fails during resolve_ref
        (
            {
                "title": "Outer",
                "type": "object",
                "properties": {"bad": {"$ref": "#/$defs/DoesNotExist"}},
            },
            ReferenceError,
        ),
    ],
)
def test_reused_builder_recovers_after_failed_build(failing_schema, expected_error):
    """Exceptions during top-level or nested $ref builds must clean up state so subsequent recursive builds succeed."""
    builder = PydanticModelBuilder()

    with pytest.raises(expected_error):
        builder.create_pydantic_model(failing_schema)

    recursive_schema = {
        "title": "TreeWrapper",
        "type": "object",
        "properties": {"root": {"$ref": "#/$defs/Node"}},
        "required": ["root"],
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {
                    "value": {"type": "integer"},
                    "next": {"$ref": "#/$defs/Node"},
                },
                "required": ["value"],
            }
        },
    }

    model = builder.create_pydantic_model(recursive_schema)

    assert model.__pydantic_complete__ is True
    node_cls = model.model_fields["root"].annotation
    assert node_cls.__pydantic_complete__ is True
    assert node_cls.model_fields["next"].annotation is node_cls

    instance = model(root={"value": 1, "next": {"value": 2}})
    assert instance.root.value == 1
    assert instance.root.next.value == 2
    assert instance.root.next.next is None


def test_reused_builder_recursive_schemas_do_not_leak_forward_refs():
    """Sequential recursive schemas on the same builder must not leak forward-ref mappings."""
    builder = PydanticModelBuilder()

    recursive_a = {
        "$ref": "#/$defs/Node",
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "child": {"$ref": "#/$defs/Node"},
                },
                "required": ["label"],
            }
        },
    }
    recursive_b = {
        "$ref": "#/$defs/Node",
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {
                    "count": {"type": "integer"},
                    "child": {"$ref": "#/$defs/Node"},
                },
                "required": ["count"],
            }
        },
    }

    node_a = builder.create_pydantic_model(recursive_a)
    node_b = builder.create_pydantic_model(recursive_b)

    assert node_a is not node_b
    assert node_a.__pydantic_complete__ is True
    assert node_b.__pydantic_complete__ is True
    assert node_a.model_fields["child"].annotation is node_a
    assert node_b.model_fields["child"].annotation is node_b

    inst_a = node_a(label="root", child={"label": "leaf"})
    inst_b = node_b(count=1, child={"count": 2})
    assert inst_a.child.label == "leaf"
    assert inst_b.child.count == 2
