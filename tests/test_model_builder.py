from typing import ForwardRef

import pytest
from pydantic import BaseModel, Field, ValidationError
from typing_extensions import TypeAliasType

# Explicitly import custom TypeError with an alias
from json_schema_to_pydantic.exceptions import SchemaError, TypeError as JsonSchemaTypeError
from json_schema_to_pydantic.model_builder import PydanticModelBuilder


class CustomBaseModel(BaseModel):
    test_case: str = Field(default="test", description="A test case")


def test_basic_model_creation():
    """Test basic model creation with simple properties."""
    builder = PydanticModelBuilder(base_model_type=CustomBaseModel)
    schema = {
        "title": "TestModel",
        "description": "A test model",
        "type": "object",
        "properties": {"name": {"type": "string"}, "age": {"type": "integer"}},
        "required": ["name"],
    }

    model = builder.create_pydantic_model(schema, CustomBaseModel)

    assert model.__name__ == "TestModel"
    assert model.__doc__ == "A test model"
    assert issubclass(model, CustomBaseModel)

    # Test instance creation
    instance = model(name="test", age=25)
    assert instance.name == "test"
    assert instance.age == 25

    # Test required field validation
    with pytest.raises(ValueError):
        model(age=25)


def test_model_builder_constructor_with_undefined_arrays():
    """Test PydanticModelBuilder constructor with allow_undefined_array_items parameter."""
    builder = PydanticModelBuilder()

    schema = {
        "type": "object",
        "properties": {
            "data": {"type": "array"}  # No items defined
        },
    }

    # Should work without explicitly passing allow_undefined_array_items to create_pydantic_model
    model = builder.create_pydantic_model(schema, allow_undefined_array_items=True)
    instance = model(data=[1, 2, 3])
    assert instance.data == [1, 2, 3]


def test_nested_model_creation():
    """Test creation of models with nested objects."""
    builder = PydanticModelBuilder()
    schema = {
        "type": "object",
        "properties": {
            "user": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "address": {
                        "type": "object",
                        "properties": {"street": {"type": "string"}},
                    },
                },
            }
        },
    }

    model = builder.create_pydantic_model(schema)
    instance = model(user={"name": "John", "address": {"street": "Main St"}})

    assert isinstance(instance.user, BaseModel)
    assert isinstance(instance.user.address, BaseModel)
    assert instance.user.name == "John"
    assert instance.user.address.street == "Main St"


def test_nested_undefined_array_items():
    """Test handling of nested objects with undefined array items."""
    builder = PydanticModelBuilder()
    schema = {
        "type": "object",
        "properties": {
            "user": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "tags": {"type": "array"},  # No items defined
                },
            }
        },
    }

    # Should raise error with default settings
    # Use the explicit alias in pytest.raises
    with pytest.raises(JsonSchemaTypeError):
        builder.create_pydantic_model(schema)

    # Should work with allow_undefined_array_items=True
    model = builder.create_pydantic_model(schema, allow_undefined_array_items=True)
    instance = model(user={"name": "John", "tags": ["admin", "user"]})
    assert instance.user.name == "John"
    assert instance.user.tags == ["admin", "user"]


def test_model_with_references():
    """Test model creation with schema references."""
    builder = PydanticModelBuilder()
    schema = {
        "type": "object",
        "properties": {"current_pet": {"$ref": "#/definitions/Pet"}},
        "definitions": {
            "Pet": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "type": {"type": "string"}},
            }
        },
    }

    model = builder.create_pydantic_model(schema)
    instance = model(current_pet={"name": "Fluffy", "type": "cat"})

    assert isinstance(instance.current_pet, BaseModel)
    assert instance.current_pet.name == "Fluffy"


def test_predefined_models_builder_reuses_definition_model():
    class PetModel(BaseModel):
        name: str
        type: str

    builder = PydanticModelBuilder(
        predefined_models={"#/definitions/Pet": PetModel}
    )
    schema = {
        "type": "object",
        "properties": {"current_pet": {"$ref": "#/definitions/Pet"}},
        "definitions": {
            "Pet": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "type": {"type": "string"}},
            }
        },
    }

    model = builder.create_pydantic_model(schema)
    instance = model(current_pet={"name": "Fluffy", "type": "cat"})
    assert type(instance.current_pet) is PetModel


def test_predefined_models_create_model_reuses_defs_model():
    from json_schema_to_pydantic import create_model

    class SharedType(BaseModel):
        value: str

    schema = {
        "type": "object",
        "properties": {"shared": {"$ref": "#/$defs/SharedType"}},
        "$defs": {
            "SharedType": {
                "type": "object",
                "properties": {"value": {"type": "string"}},
            }
        },
    }

    model = create_model(schema, predefined_models={"#/$defs/SharedType": SharedType})
    instance = model(shared={"value": "ok"})
    assert type(instance.shared) is SharedType


def test_predefined_refs_create_model_reuses_type_alias():
    from json_schema_to_pydantic import create_model

    some_type = TypeAliasType("SomeType", list[str])
    schema = {
        "type": "object",
        "properties": {"some_value": {"$ref": "#/definitions/SomeType"}},
        "definitions": {"SomeType": {"type": "array", "items": {"type": "string"}}},
    }

    model = create_model(schema, predefined_refs={"#/definitions/SomeType": some_type})
    instance = model(some_value=["a", "b"])
    assert instance.some_value == ["a", "b"]


def test_predefined_refs_top_level_ref_returns_root_model():
    from json_schema_to_pydantic import create_model

    some_type = TypeAliasType("SomeType", list[str])
    schema = {"$ref": "#/definitions/SomeType"}
    root_schema = {
        "definitions": {"SomeType": {"type": "array", "items": {"type": "string"}}}
    }

    model = create_model(
        schema,
        root_schema=root_schema,
        predefined_refs={"#/definitions/SomeType": some_type},
    )
    instance = model(root=["a", "b"])
    assert instance.root == ["a", "b"]
    assert model.__name__ == "SomeType"


def test_predefined_refs_top_level_ref_model_is_cached():
    some_type = TypeAliasType("SomeType", list[str])
    builder = PydanticModelBuilder(predefined_refs={"#/definitions/SomeType": some_type})
    schema = {"$ref": "#/definitions/SomeType"}
    root_schema = {
        "definitions": {"SomeType": {"type": "array", "items": {"type": "string"}}}
    }

    first = builder.create_pydantic_model(schema, root_schema=root_schema)
    second = builder.create_pydantic_model(schema, root_schema=root_schema)
    assert first is second


def test_predefined_models_validation_requires_local_ref_keys():
    with pytest.raises(ValueError, match="Keys must be local JSON Pointer refs"):
        PydanticModelBuilder(predefined_models={"http://example.com/Pet": BaseModel})


def test_predefined_models_validation_rejects_empty_pointer_segments():
    with pytest.raises(ValueError, match="without empty path segments"):
        PydanticModelBuilder(predefined_models={"#/": BaseModel})

    with pytest.raises(ValueError, match="without empty path segments"):
        PydanticModelBuilder(predefined_models={"#/definitions//Pet": BaseModel})


def test_predefined_models_validation_requires_basemodel_subclasses():
    with pytest.raises(ValueError, match="must be subclasses of pydantic.BaseModel"):
        PydanticModelBuilder(predefined_models={"#/definitions/Pet": str})


def test_predefined_models_validation_requires_subclass_of_configured_base_model_type():
    class CustomBase(BaseModel):
        base_field: str = "x"

    class DifferentBase(BaseModel):
        pass

    with pytest.raises(ValueError, match="must be subclasses of the configured base_model_type"):
        PydanticModelBuilder(
            base_model_type=CustomBase,
            predefined_models={"#/definitions/Pet": DifferentBase},
        )


def test_predefined_models_validation_requires_mapping():
    with pytest.raises(ValueError, match="predefined_models must be a dict"):
        PydanticModelBuilder(predefined_models=[])  # type: ignore[arg-type]


def test_predefined_refs_validation_requires_mapping():
    with pytest.raises(ValueError, match="predefined_refs must be a dict"):
        PydanticModelBuilder(predefined_refs=[])  # type: ignore[arg-type]


def test_predefined_refs_validation_rejects_invalid_annotation():
    with pytest.raises(ValueError, match="must be a valid Pydantic-compatible type annotation"):
        PydanticModelBuilder(predefined_refs={"#/definitions/SomeType": 123})


def test_predefined_models_and_refs_conflict_on_same_key():
    class SomeModel(BaseModel):
        value: str

    with pytest.raises(ValueError, match="Duplicate predefined refs found"):
        PydanticModelBuilder(
            predefined_models={"#/definitions/SomeType": SomeModel},
            predefined_refs={"#/definitions/SomeType": list[str]},
        )


def test_model_with_combiners():
    """Test model creation with schema combiners."""
    builder = PydanticModelBuilder()
    schema = {
        "type": "object",
        "properties": {
            "mixed_field": {
                "oneOf": [
                    {
                        "type": "object",
                        "properties": {
                            "type": {"const": "a"},
                            "value": {"type": "string"},
                        },
                    },
                    {
                        "type": "object",
                        "properties": {
                            "type": {"const": "b"},
                            "value": {"type": "integer"},
                        },
                    },
                ]
            }
        },
    }

    model = builder.create_pydantic_model(schema)

    # Test both variants
    instance1 = model(mixed_field={"type": "a", "value": "test"})
    instance2 = model(mixed_field={"type": "b", "value": 42})

    assert instance1.mixed_field.root.type == "a"
    assert instance1.mixed_field.root.value == "test"
    assert instance2.mixed_field.root.type == "b"
    assert instance2.mixed_field.root.value == 42


def test_complex_schema_with_undefined_arrays():
    """Test handling of complex schemas with multiple undefined arrays."""
    builder = PydanticModelBuilder()
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "tags": {"type": "array"},  # No items defined
            "metadata": {
                "type": "object",
                "properties": {
                    "categories": {"type": "array"},  # No items defined
                    "flags": {"type": "array"},  # No items defined
                },
            },
            "history": {
                "type": "array",  # Array of objects with undefined arrays
                "items": {
                    "type": "object",
                    "properties": {
                        "timestamp": {"type": "string"},
                        "actions": {"type": "array"},  # No items defined
                    },
                },
            },
        },
    }

    # Should work with allow_undefined_array_items=True
    model = builder.create_pydantic_model(schema, allow_undefined_array_items=True)

    # Create a complex instance
    instance = model(
        name="Test",
        tags=["important", "urgent"],
        metadata={"categories": ["A", "B", "C"], "flags": [True, False, True]},
        history=[
            {"timestamp": "2023-01-01", "actions": ["created", "modified"]},
            {
                "timestamp": "2023-01-02",
                "actions": ["reviewed", 123, {"status": "approved"}],
            },
        ],
    )

    # Verify all data is correctly stored
    assert instance.name == "Test"
    assert instance.tags == ["important", "urgent"]
    assert instance.metadata.categories == ["A", "B", "C"]
    assert instance.metadata.flags == [True, False, True]
    # Access history items as Pydantic models
    assert instance.history[0].timestamp == "2023-01-01"
    assert instance.history[0].actions == ["created", "modified"]
    assert instance.history[1].actions == ["reviewed", 123, {"status": "approved"}]


def test_root_level_features():
    """Test handling of root level schema features."""
    builder = PydanticModelBuilder()
    schema = {
        "title": "CustomModel",
        "description": "A model with root level features",
        "type": "object",
        "properties": {"field": {"type": "string"}},
        "$defs": {  # Test both $defs and definitions
            "SubType": {
                "type": "object",
                "properties": {"subfield": {"type": "string"}},
            }
        },
    }

    model = builder.create_pydantic_model(schema)
    assert model.__name__ == "CustomModel"
    assert model.__doc__ == "A model with root level features"

    # Test that $defs are properly handled when referenced
    schema_with_ref = {
        "type": "object",
        "properties": {"sub": {"$ref": "#/$defs/SubType"}},
    }
    model_with_ref = builder.create_pydantic_model(schema_with_ref, schema)
    instance = model_with_ref(sub={"subfield": "test"})
    assert instance.sub.subfield == "test"


def test_undefined_array_items():
    """Test handling of arrays without defined item types."""
    # Test with default behavior (should raise error)
    builder = PydanticModelBuilder()
    schema = {"type": "object", "properties": {"tags": {"type": "array"}}}

    # Use the explicit alias in pytest.raises
    with pytest.raises(
        JsonSchemaTypeError, match="Array type must specify 'items' schema"
    ):
        builder.create_pydantic_model(schema)

    # Test with allow_undefined_array_items=True
    model = builder.create_pydantic_model(schema, allow_undefined_array_items=True)

    # Should create a model with List[Any] field
    instance = model(tags=["tag1", "tag2"])
    assert instance.tags == ["tag1", "tag2"]

    # Should accept any type of items
    instance = model(tags=[1, "two", 3.0, True])
    assert instance.tags == [1, "two", 3.0, True]


def test_undefined_type():
    """Test handling of schemas without an explicit type."""
    # Test with default behavior (should raise error)
    builder = PydanticModelBuilder()
    schema = {"type": "object", "properties": {"metadata": {"description": "Any metadata"}}}

    # Use the explicit alias in pytest.raises
    with pytest.raises(
        JsonSchemaTypeError, match="Schema must specify a type. Set allow_undefined_type=True"
    ):
        builder.create_pydantic_model(schema)

    # Test with allow_undefined_type=True
    model = builder.create_pydantic_model(schema, allow_undefined_type=True)

    # Should create a model with Any field
    instance = model(metadata={"key": "value"})
    assert instance.metadata == {"key": "value"}

    # Should accept any type
    instance = model(metadata=[1, "two", 3.0, True])
    assert instance.metadata == [1, "two", 3.0, True]


def test_create_model_function():
    """Test the create_model function from the package."""
    from json_schema_to_pydantic import create_model

    # Test with undefined array items and allow_undefined_array_items=True
    schema = {"type": "object", "properties": {"tools": {"type": "array"}}}

    # Should raise error with default settings
    # Use the explicit alias in pytest.raises
    with pytest.raises(JsonSchemaTypeError):
        model = create_model(schema)

    # Should work with allow_undefined_array_items=True
    model = create_model(schema, allow_undefined_array_items=True)
    instance = model(tools=["hammer", "screwdriver"])
    assert instance.tools == ["hammer", "screwdriver"]


def test_json_schema_extra_support():
    """Test json_schema_extra support for both models and fields."""
    builder = PydanticModelBuilder()
    
    # Test field-level json_schema_extra
    field_schema = {
        "title": "FieldTestModel",
        "type": "object",
        "properties": {
            "field_with_extra": {
                "type": "string",
                "description": "A field with extra properties",
                "is_core_field": True,
                "custom_validation": "email",
                "ui_hint": "large_text"
            },
            "normal_field": {
                "type": "integer", 
                "description": "A normal field"
            }
        },
        "required": ["field_with_extra"]
    }
    
    model = builder.create_pydantic_model(field_schema)
    
    # Check field with json_schema_extra
    field_info = model.model_fields["field_with_extra"]
    assert field_info.json_schema_extra == {
        "is_core_field": True,
        "custom_validation": "email", 
        "ui_hint": "large_text"
    }
    assert field_info.description == "A field with extra properties"
    
    # Check normal field has no json_schema_extra
    normal_field_info = model.model_fields["normal_field"]
    assert normal_field_info.json_schema_extra is None
    assert normal_field_info.description == "A normal field"
    
    # Test model-level json_schema_extra
    model_schema = {
        "title": "ModelTestModel",
        "type": "object", 
        "description": "A model with extra properties",
        "properties": {
            "field": {"type": "string"}
        },
        "examples": [{"field": "example_value"}],
        "ui_config": {"theme": "dark"},
        "version": "1.0.0"
    }
    
    model_with_extra = builder.create_pydantic_model(model_schema)
    generated_schema = model_with_extra.model_json_schema()
    
    # Check model-level json_schema_extra is preserved
    assert "examples" in generated_schema
    assert generated_schema["examples"] == [{"field": "example_value"}]
    assert "ui_config" in generated_schema
    assert generated_schema["ui_config"] == {"theme": "dark"}
    assert "version" in generated_schema
    assert generated_schema["version"] == "1.0.0"
    
    # Standard properties should still be present
    assert generated_schema["title"] == "ModelTestModel"
    assert generated_schema["type"] == "object"
    assert "properties" in generated_schema
    
    # Test roundtrip: create model from generated schema
    roundtrip_model = builder.create_pydantic_model(generated_schema)
    roundtrip_schema = roundtrip_model.model_json_schema()
    
    # Should be identical
    assert roundtrip_schema == generated_schema


def test_json_schema_extra_with_user_example():
    """Test the exact user example from the issue."""
    from pydantic import BaseModel, Field, ConfigDict
    
    # Original model as user defined
    class A(BaseModel):
        v: int = Field(..., description="This is a field", is_core_field=True)
        model_config = ConfigDict(json_schema_extra={'examples': [{'a': 'Foo'}]})
    
    # Get schema and reconstruct
    schema = A.model_json_schema()
    builder = PydanticModelBuilder()
    A_recon = builder.create_pydantic_model(schema)
    
    # Check that everything matches
    original_schema = A.model_json_schema()
    reconstructed_schema = A_recon.model_json_schema()
    
    assert original_schema == reconstructed_schema
    assert A.model_fields['v'].json_schema_extra == A_recon.model_fields['v'].json_schema_extra
    
    # Test model functionality
    instance = A_recon(v=42)
    assert instance.v == 42


@pytest.mark.parametrize("populate_by_name", [True, False])
def test_model_with_underscore_property(populate_by_name):
    """Test model creation with properties that start with an underscore."""
    builder = PydanticModelBuilder(base_model_type=CustomBaseModel)
    schema = {
        "title": "TestModel",
        "description": "A test model",
        "type": "object",
        "properties": {"_name": {"type": "string"}, "age": {"type": "integer"}},
        "required": ["_name"],
    }

    model = builder.create_pydantic_model(schema, populate_by_name=populate_by_name)

    assert model.__name__ == "TestModel"
    assert model.__doc__ == "A test model"
    assert issubclass(model, CustomBaseModel)

    # Test instance creation
    instance = model(_name="test", age=25)
    assert instance.name == "test"
    assert instance.age == 25
    assert instance.model_dump(by_alias=True) == {"_name": "test", "age": 25, "test_case": "test"}

    if populate_by_name:
        instance = model(name="test2", age=30)
        assert instance.name == "test2"
        assert instance.age == 30
        assert instance.model_dump(by_alias=True) == {"_name": "test2", "age": 30, "test_case": "test"}
    else:
        with pytest.raises(ValidationError, match="1 validation error for TestModel\n_name"):
            model(name="test", age=25)

    # Test required field validation
    with pytest.raises(ValueError):
        model(age=25)


def test_nested_model_with_underscore_property():
    """Test nested model creation with properties that start with an underscore."""
    builder = PydanticModelBuilder()
    schema = {
        "type": "object",
        "properties": {
            "user": {
                "type": "object",
                "properties": {
                    "_name": {"type": "string"},
                    "address": {
                        "type": "object",
                        "properties": {"_street": {"type": "string"}},
                    },
                },
            }
        },
    }

    model = builder.create_pydantic_model(schema)
    instance = model(user={"_name": "John", "address": {"_street": "Main St"}})

    assert isinstance(instance.user, BaseModel)
    assert isinstance(instance.user.address, BaseModel)
    assert instance.user.name == "John"
    assert instance.user.address.street == "Main St"


def test_model_with_underscore_collision():
    """Test model creation with properties that collide after removing underscore."""
    builder = PydanticModelBuilder()
    schema = {
        "title": "CollisionModel",
        "description": "A model with colliding properties",
        "type": "object",
        "properties": {"_name": {"type": "string"}, "name": {"type": "string"}},
        "required": ["_name", "name"],
    }

    with pytest.raises(SchemaError, match="Duplicate field name after sanitization: 'name'"):
        builder.create_pydantic_model(schema)


def test_model_with_one_of_combiner_with_underscore_property():
    """Test model creation with combiners and properties that start with an underscore."""
    builder = PydanticModelBuilder()
    schema = {
        "type": "object",
        "properties": {
            "mixed_field": {
                "oneOf": [
                    {
                        "type": "object",
                        "properties": {
                            "_type": {"const": "a"},
                            "value": {"type": "string"},
                        },
                    },
                    {
                        "type": "object",
                        "properties": {
                            "_type": {"const": "b"},
                            "value": {"type": "integer"},
                        },
                    },
                ]
            }
        },
    }

    model = builder.create_pydantic_model(schema, populate_by_name=True)

    # Test both variants
    instance1 = model(mixed_field={"_type": "a", "value": "test"})
    instance2 = model(mixed_field={"_type": "b", "value": 42})

    assert instance1.mixed_field.type == "a"
    assert instance1.mixed_field.value == "test"
    assert instance2.mixed_field.type == "b"
    assert instance2.mixed_field.value == 42


def test_model_with_all_of_combiner_with_underscore_property():
    """Test model creation with allOf combiners and properties that start with an underscore."""
    builder = PydanticModelBuilder()
    schema = {
        "type": "object",
        "properties": {
            "combined_field": {
                "allOf": [
                    {"type": "object", "properties": {"_name": {"type": "string"}}},
                    {"type": "object", "properties": {"age": {"type": "integer"}}}
                ]
            }
        },
    }

    model = builder.create_pydantic_model(schema, populate_by_name=True)

    instance = model(combined_field={"_name": "Alice", "age": 30})
    assert instance.combined_field.name == "Alice"
    assert instance.combined_field.age == 30


@pytest.mark.parametrize(
    "definition, valid_value, invalid_value",
    [
        (
            {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]},
            ["python3"],
            1,
        ),
        (
            {"oneOf": [{"type": "string"}, {"type": "integer"}]},
            5,
            [],
        ),
        ({"type": "array", "items": {"type": "string"}}, ["a"], "a"),
        ({"type": "string", "enum": ["a", "b"]}, "b", "c"),
        ({"type": "string"}, "a", []),
    ],
    ids=["anyOf", "oneOf", "array", "enum", "string"],
)
def test_non_model_ref_referenced_multiple_times(definition, valid_value, invalid_value):
    """Repeated refs to a non-object definition resolve to the same type (issue #44)."""
    builder = PydanticModelBuilder()
    schema = {
        "type": "object",
        "properties": {
            "first": {"$ref": "#/$defs/Shared"},
            "second": {"$ref": "#/$defs/Shared"},
        },
        "$defs": {"Shared": definition},
    }

    model = builder.create_pydantic_model(schema)

    first = model.model_fields["first"].annotation
    second = model.model_fields["second"].annotation
    assert first == second
    assert not isinstance(second, (str, ForwardRef))
    assert model(first=valid_value, second=valid_value).second == valid_value
    with pytest.raises(ValidationError):
        model(second=invalid_value)


def test_combiner_ref_referenced_multiple_times_in_nested_model():
    """Reproduction from issue #44: a nested model referencing the same anyOf twice."""
    builder = PydanticModelBuilder()
    schema = {
        "type": "object",
        "properties": {"python": {"$ref": "#/$defs/PythonConfig"}},
        "$defs": {
            "Either": {
                "anyOf": [
                    {"type": "string"},
                    {"type": "array", "items": {"type": "string"}},
                ]
            },
            "PythonConfig": {
                "type": "object",
                "properties": {
                    "python_binary": {"$ref": "#/$defs/Either"},
                    "custom_tools": {"$ref": "#/$defs/Either"},
                },
            },
        },
    }

    model = builder.create_pydantic_model(schema)

    python_config = model.model_fields["python"].annotation
    assert (
        python_config.model_fields["python_binary"].annotation
        == python_config.model_fields["custom_tools"].annotation
    )
    instance = model(python={"python_binary": "python3", "custom_tools": ["ruff"]})
    assert instance.python.custom_tools == ["ruff"]


def test_ref_model_field_default_validated_as_model_instance():
    """Reproduction from issue #52: $ref object default should be a model instance, not a raw dict."""
    import warnings

    schema = {
        "title": "Config",
        "type": "object",
        "properties": {
            "inner": {
                "$ref": "#/$defs/Inner",
                "default": {"name": "x"},
            },
        },
        "$defs": {
            "Inner": {
                "type": "object",
                "properties": {"name": {"type": "string", "default": "x"}},
            },
        },
    }

    Config = PydanticModelBuilder().create_pydantic_model(schema)
    Inner = Config.model_fields["inner"].annotation

    config1 = Config()
    config2 = Config()
    assert isinstance(config1.inner, Inner)
    assert config1.inner.name == "x"
    # Mutable defaults should not be shared across model instances
    assert config1.inner is not config2.inner

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert config1.model_dump() == {"inner": {"name": "x"}}


def test_inline_nested_object_and_list_defaults_validated():
    """Inline object defaults and list-of-model defaults should be validated into model instances."""
    import warnings

    schema = {
        "title": "Root",
        "type": "object",
        "properties": {
            "nested": {
                "type": "object",
                "properties": {"count": {"type": "integer"}},
                "default": {"count": 3},
            },
            "items": {
                "type": "array",
                "items": {"$ref": "#/$defs/Item"},
                "default": [{"label": "a"}, {"label": "b"}],
            },
            "nullable_default": {
                "type": "string",
                "default": None,
            },
        },
        "$defs": {
            "Item": {
                "type": "object",
                "properties": {"label": {"type": "string"}},
            }
        },
    }

    Root = PydanticModelBuilder().create_pydantic_model(schema)
    Nested = Root.model_fields["nested"].annotation
    Item = Root.model_fields["items"].annotation.__args__[0]

    inst = Root()
    assert isinstance(inst.nested, Nested)
    assert inst.nested.count == 3
    assert all(isinstance(it, Item) for it in inst.items)
    assert [it.label for it in inst.items] == ["a", "b"]
    assert inst.nullable_default is None

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert inst.model_dump() == {
            "nested": {"count": 3},
            "items": [{"label": "a"}, {"label": "b"}],
            "nullable_default": None,
        }


def test_recursive_ref_model_default_validated():
    """Recursive $ref model fields with dict defaults should validate after model_rebuild."""
    schema = {
        "title": "Tree",
        "type": "object",
        "properties": {
            "root": {
                "$ref": "#/$defs/Node",
                "default": {"val": 1, "child": {"val": 2}},
            }
        },
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {
                    "val": {"type": "integer"},
                    "child": {"$ref": "#/$defs/Node"},
                },
            }
        },
    }

    Tree = PydanticModelBuilder().create_pydantic_model(schema)
    Node = Tree.model_fields["root"].annotation

    tree = Tree()
    assert isinstance(tree.root, Node)
    assert isinstance(tree.root.child, Node)
    assert tree.root.val == 1
    assert tree.root.child.val == 2
