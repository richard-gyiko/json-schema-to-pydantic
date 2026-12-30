"""Regression tests for safe forward-reference handling during model generation."""

import pytest

from json_schema_to_pydantic import create_model


def test_recursive_defs_expression_not_evaluated(capsys):
    """A self-referential $defs key must never be evaluated as Python code."""
    name = "print(4242)or(dict)"
    ref = f"#/$defs/{name}"
    schema = {
        "title": "Tool",
        "type": "object",
        "properties": {"r": {"$ref": ref}},
        "$defs": {
            name: {
                "type": "object",
                "properties": {"a": {"$ref": ref}},
            }
        },
    }

    model = create_model(schema)

    captured = capsys.readouterr()
    assert "4242" not in captured.out
    assert model.__pydantic_complete__
    instance = model(r={"a": {}})
    assert instance.r.a.a is None


def test_recursive_property_ref_expression_not_evaluated(capsys):
    """A self-referential #/properties/NAME ref must never be evaluated as Python code."""
    name = "print(4243)or(dict)"
    schema = {
        "title": "Tool",
        "type": "object",
        "properties": {
            name: {
                "type": "object",
                "properties": {"a": {"$ref": f"#/properties/{name}"}},
            }
        },
    }

    model = create_model(schema)

    captured = capsys.readouterr()
    assert "4243" not in captured.out
    assert model.__pydantic_complete__


@pytest.mark.parametrize(
    "def_name",
    [
        "eval",
        "exec",
        "open",
        "print",
        "breakpoint",
        "create_model",
        "Field",
        "BaseModel",
        "dict",
        "int",
        "_Ref0",
    ],
)
def test_recursive_defs_matching_builtins_or_globals(def_name):
    """Plain-identifier $defs keys matching builtins/globals must resolve to the model, not the global."""
    ref = f"#/$defs/{def_name}"
    schema = {
        "title": "Tool",
        "type": "object",
        "properties": {"r": {"$ref": ref}},
        "$defs": {
            def_name: {
                "title": "CustomTitle",
                "type": "object",
                "properties": {"a": {"$ref": ref}},
            }
        },
    }

    model = create_model(schema)

    assert model.__pydantic_complete__
    r_cls = model.model_fields["r"].annotation
    assert r_cls.__name__ == "CustomTitle"
    assert r_cls.model_fields["a"].annotation is r_cls
    instance = model(r={"a": {}})
    assert instance.r.a.a is None


def test_recursive_non_class_array_def_not_evaluated(capsys):
    """A recursive array $defs entry must not evaluate its name and must rebuild cleanly."""
    name = "print(4244)or(dict)"
    ref = f"#/$defs/{name}"
    schema = {
        "title": "Tool",
        "type": "object",
        "properties": {
            "sub": {"type": "object", "properties": {"r1": {"$ref": ref}}},
            "r2": {"$ref": ref},
        },
        "$defs": {
            name: {
                "type": "array",
                "items": {"$ref": ref},
            }
        },
    }

    model = create_model(schema)

    captured = capsys.readouterr()
    assert "4244" not in captured.out
    assert model.__pydantic_complete__
    instance = model(sub={"r1": [[], [1, 2]]}, r2=[[3]])
    assert instance.sub.r1 == [[], [1, 2]]
    assert instance.r2 == [[3]]


def test_top_level_recursive_array_ref_not_evaluated(capsys):
    """A top-level $ref to a recursive array must not evaluate its name and must rebuild cleanly."""
    name = "print(4245)or(dict)"
    ref = f"#/$defs/{name}"
    schema = {
        "$ref": ref,
        "$defs": {
            name: {
                "type": "array",
                "items": {"$ref": ref},
            }
        },
    }

    model = create_model(schema)

    captured = capsys.readouterr()
    assert "4245" not in captured.out
    assert model.__pydantic_complete__
    assert model([[], [[]]]).model_dump() == [[], [[]]]


def test_mutually_recursive_defs_not_evaluated(capsys):
    """Mutually recursive $defs keys must never be evaluated as Python code."""
    name_a = "print(4246)or(dict)"
    name_b = "print(4247)or(dict)"
    ref_a = f"#/$defs/{name_a}"
    ref_b = f"#/$defs/{name_b}"
    schema = {
        "title": "Tool",
        "type": "object",
        "properties": {"a": {"$ref": ref_a}},
        "$defs": {
            name_a: {"type": "object", "properties": {"b": {"$ref": ref_b}}},
            name_b: {"type": "object", "properties": {"a": {"$ref": ref_a}}},
        },
    }

    model = create_model(schema)

    captured = capsys.readouterr()
    assert "4246" not in captured.out
    assert "4247" not in captured.out
    assert model.__pydantic_complete__
    instance = model(a={"b": {"a": {}}})
    assert instance.a.b.a.b is None


def test_recursive_all_of_def_not_evaluated(capsys):
    """A recursive allOf $defs entry must not evaluate its name and must resolve to itself."""
    name = "print(4248)or(dict)"
    ref = f"#/$defs/{name}"
    schema = {
        "title": "Tool",
        "type": "object",
        "properties": {"r": {"$ref": ref}},
        "$defs": {
            name: {
                "allOf": [
                    {"type": "object", "properties": {"val": {"type": "string"}}},
                    {"type": "object", "properties": {"child": {"$ref": ref}}},
                ]
            }
        },
    }

    model = create_model(schema)

    captured = capsys.readouterr()
    assert "4248" not in captured.out
    assert model.__pydantic_complete__
    instance = model(r={"val": "root", "child": {"val": "leaf"}})
    assert instance.r.child.val == "leaf"


def test_recursive_one_of_union_def_not_evaluated(capsys):
    """A recursive oneOf union $defs entry must not evaluate its name and must rebuild cleanly."""
    name = "print(4249)or(dict)"
    ref = f"#/$defs/{name}"
    schema = {
        "title": "Tool",
        "type": "object",
        "properties": {"r": {"$ref": ref}},
        "$defs": {
            name: {
                "oneOf": [
                    {"type": "string"},
                    {"type": "array", "items": {"$ref": ref}},
                ]
            }
        },
    }

    model = create_model(schema)

    captured = capsys.readouterr()
    assert "4249" not in captured.out
    assert model.__pydantic_complete__
    assert model(r=["a", ["b"]]).r == ["a", ["b"]]


def test_recursive_one_of_discriminated_union_not_evaluated(capsys):
    """A recursive oneOf discriminated union must not evaluate its name and must rebuild cleanly."""
    name = "print(4250)or(dict)"
    ref = f"#/$defs/{name}"
    schema = {
        "title": "Tool",
        "type": "object",
        "properties": {"expr": {"$ref": ref}},
        "$defs": {
            name: {
                "oneOf": [
                    {
                        "type": "object",
                        "properties": {
                            "type": {"const": "lit"},
                            "value": {"type": "integer"},
                        },
                        "required": ["type", "value"],
                    },
                    {
                        "type": "object",
                        "properties": {
                            "type": {"const": "neg"},
                            "operand": {"$ref": ref},
                        },
                        "required": ["type", "operand"],
                    },
                ]
            }
        },
    }

    model = create_model(schema)

    captured = capsys.readouterr()
    assert "4250" not in captured.out
    assert model.__pydantic_complete__
    instance = model(expr={"type": "neg", "operand": {"type": "lit", "value": 7}})
    assert instance.expr.root.type == "neg"
    assert instance.expr.root.operand.root.value == 7
