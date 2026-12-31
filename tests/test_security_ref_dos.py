"""Regression tests for $ref DAG DoS, recursive combiners/arrays, predefined bypasses, and depth/node limits."""

import time
from typing import List, TypeAliasType

import pytest
from pydantic import BaseModel

from json_schema_to_pydantic import (
    PydanticModelBuilder,
    ReferenceError,
    SchemaError,
    create_model,
)
from json_schema_to_pydantic.resolvers import ReferenceResolver, TypeResolver


# ---------------------------------------------------------------------------
# 1. Exponential $ref DAG ("billion laughs") DoS protection
# ---------------------------------------------------------------------------


def test_any_of_ref_dag_billion_laughs_completes_quickly():
    """A 30-level $ref DAG inside anyOf must be O(n) via caching, not O(2^n)."""
    depth = 30
    defs = {"L0": {"type": "string"}}
    for i in range(1, depth + 1):
        prev = f"#/$defs/L{i - 1}"
        defs[f"L{i}"] = {"anyOf": [{"$ref": prev}, {"$ref": prev}]}

    schema = {
        "type": "object",
        "properties": {"payload": {"$ref": f"#/$defs/L{depth}"}},
        "$defs": defs,
    }

    start = time.monotonic()
    model = create_model(schema)
    elapsed = time.monotonic() - start

    assert elapsed < 1.0, f"anyOf DAG expansion took too long: {elapsed:.3f}s"
    instance = model(payload="hello")
    assert instance.payload == "hello"


def test_all_of_ref_dag_billion_laughs_completes_quickly():
    """A 25-level $ref DAG inside allOf properties must be O(n) via caching, not O(2^n)."""
    depth = 25
    defs = {
        "L0": {
            "type": "object",
            "properties": {"leaf": {"type": "string"}},
        }
    }
    for i in range(1, depth + 1):
        prev = f"#/$defs/L{i - 1}"
        defs[f"L{i}"] = {
            "allOf": [
                {"type": "object", "properties": {"left": {"$ref": prev}}},
                {"type": "object", "properties": {"right": {"$ref": prev}}},
            ]
        }

    schema = {
        "type": "object",
        "properties": {"root": {"$ref": f"#/$defs/L{depth}"}},
        "$defs": defs,
    }

    start = time.monotonic()
    model = create_model(schema)
    elapsed = time.monotonic() - start

    assert elapsed < 1.0, f"allOf DAG expansion took too long: {elapsed:.3f}s"
    instance = model(root={})
    assert instance.root.left is None
    assert instance.root.right is None


def test_all_of_top_level_ref_dag_completes_quickly():
    """A 30-level top-level $ref DAG inside allOf must complete quickly without hanging."""
    depth = 30
    defs = {
        "L0": {
            "type": "object",
            "properties": {"leaf": {"type": "string"}},
        }
    }
    for i in range(1, depth + 1):
        prev = f"#/$defs/L{i - 1}"
        defs[f"L{i}"] = {"allOf": [{"$ref": prev}, {"$ref": prev}]}

    schema = {
        "$ref": f"#/$defs/L{depth}",
        "$defs": defs,
    }

    start = time.monotonic()
    model = create_model(schema)
    elapsed = time.monotonic() - start

    assert elapsed < 1.0, f"top-level allOf DAG took too long: {elapsed:.3f}s"
    assert issubclass(model, BaseModel)


def test_one_of_discriminated_ref_dag_completes_quickly():
    """A 25-level $ref DAG inside discriminated oneOf must be O(n) via variant caching."""
    depth = 25
    defs = {
        "A0": {
            "type": "object",
            "properties": {"type": {"const": "a0"}, "v": {"type": "string"}},
            "required": ["type"],
        },
        "B0": {
            "type": "object",
            "properties": {"type": {"const": "b0"}, "v": {"type": "integer"}},
            "required": ["type"],
        },
    }
    for i in range(1, depth + 1):
        prev_a = f"#/$defs/A{i - 1}"
        prev_b = f"#/$defs/B{i - 1}"
        defs[f"A{i}"] = {
            "type": "object",
            "properties": {
                "type": {"const": f"a{i}"},
                "c1": {"oneOf": [{"$ref": prev_a}, {"$ref": prev_b}]},
                "c2": {"oneOf": [{"$ref": prev_a}, {"$ref": prev_b}]},
            },
            "required": ["type"],
        }
        defs[f"B{i}"] = {
            "type": "object",
            "properties": {
                "type": {"const": f"b{i}"},
                "c1": {"oneOf": [{"$ref": prev_a}, {"$ref": prev_b}]},
            },
            "required": ["type"],
        }

    schema = {
        "type": "object",
        "properties": {
            "root": {"oneOf": [{"$ref": f"#/$defs/A{depth}"}, {"$ref": f"#/$defs/B{depth}"}]}
        },
        "$defs": defs,
    }

    start = time.monotonic()
    model = create_model(schema)
    elapsed = time.monotonic() - start

    assert elapsed < 1.0, f"discriminated oneOf DAG took too long: {elapsed:.3f}s"
    instance = model(root={"type": f"a{depth}"})
    assert instance.root.root.type == f"a{depth}"


# ---------------------------------------------------------------------------
# 2. Nullable recursive anyOf, oneOf, allOf, and list-typed arrays
# ---------------------------------------------------------------------------


def test_nullable_recursive_any_of():
    """Standard nullable recursive anyOf must build and validate without RecursionError."""
    schema = {
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {
                    "value": {"type": "string"},
                    "next": {
                        "anyOf": [
                            {"$ref": "#/$defs/Node"},
                            {"type": "null"},
                        ]
                    },
                },
                "required": ["value"],
            }
        },
        "$ref": "#/$defs/Node",
    }

    model = create_model(schema)
    assert model.__pydantic_complete__

    leaf = model(value="leaf", next=None)
    assert leaf.value == "leaf"
    assert leaf.next is None

    chain = model(value="head", next={"value": "mid", "next": {"value": "tail", "next": None}})
    assert chain.value == "head"
    assert chain.next.value == "mid"
    assert chain.next.next.value == "tail"
    assert chain.next.next.next is None


def test_recursive_list_typed_array():
    """Recursive list-typed array (['array', 'null']) must not raise RecursionError."""
    schema = {
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "children": {
                        "type": ["array", "null"],
                        "items": {"$ref": "#/$defs/Node"},
                    },
                },
                "required": ["name"],
            }
        },
        "$ref": "#/$defs/Node",
    }

    model = create_model(schema)
    assert model.__pydantic_complete__

    leaf = model(name="leaf", children=None)
    assert leaf.children is None

    tree = model(
        name="root",
        children=[
            {"name": "c1", "children": [{"name": "gc1", "children": None}]},
            {"name": "c2"},
        ],
    )
    assert tree.name == "root"
    assert len(tree.children) == 2
    assert tree.children[0].name == "c1"
    assert tree.children[0].children[0].name == "gc1"
    assert tree.children[1].children is None


def test_direct_circular_all_of_raises_reference_error():
    """A direct circular $ref in allOf must raise ReferenceError (SchemaError), not RecursionError."""
    schema = {
        "$defs": {
            "Loop": {
                "allOf": [
                    {"$ref": "#/$defs/Loop"},
                    {"type": "object", "properties": {"x": {"type": "string"}}},
                ]
            }
        },
        "$ref": "#/$defs/Loop",
    }

    with pytest.raises(ReferenceError, match="Circular reference detected"):
        create_model(schema)


def test_standalone_type_resolver_circular_array_raises_reference_error():
    """Direct TypeResolver.resolve_type on a circular array ref must raise ReferenceError, not RecursionError."""
    resolver = TypeResolver()
    root_schema = {
        "$defs": {
            "Loop": {
                "type": ["array", "null"],
                "items": {"$ref": "#/$defs/Loop"},
            }
        }
    }
    with pytest.raises(ReferenceError, match="Circular reference detected"):
        resolver.resolve_type(root_schema["$defs"]["Loop"], root_schema)


# ---------------------------------------------------------------------------
# 3. predefined_models and predefined_refs preservation across combiners,
#    list-typed arrays, and chained $ref aliases
# ---------------------------------------------------------------------------


class PredefinedUser(BaseModel):
    username: str


class PredefinedDog(BaseModel):
    type: str
    bark: bool


def test_predefined_model_preserved_in_any_of():
    """predefined_models must be reused inside anyOf (not rebuilt from $defs)."""
    schema = {
        "type": "object",
        "properties": {
            "owner": {
                "anyOf": [
                    {"$ref": "#/$defs/User"},
                    {"type": "null"},
                ]
            }
        },
        "$defs": {
            "User": {
                "type": "object",
                "properties": {"username": {"type": "string"}},
            }
        },
    }

    model = create_model(schema, predefined_models={"#/$defs/User": PredefinedUser})
    instance = model(owner={"username": "alice"})
    assert type(instance.owner) is PredefinedUser
    assert model(owner=None).owner is None


def test_predefined_ref_preserved_in_any_of():
    """predefined_refs must be reused inside anyOf even when ref is absent from $defs."""
    tag_list = TypeAliasType("TagList", List[str])
    schema = {
        "type": "object",
        "properties": {
            "tags": {
                "anyOf": [
                    {"$ref": "#/$defs/Tags"},
                    {"type": "null"},
                ]
            }
        },
    }

    model = create_model(schema, predefined_refs={"#/$defs/Tags": tag_list})
    assert model(tags=["a", "b"]).tags == ["a", "b"]
    assert model(tags=None).tags is None


def test_predefined_model_preserved_in_one_of():
    """predefined_models must be reused inside oneOf (including discriminated-looking schemas)."""
    schema = {
        "type": "object",
        "properties": {
            "pet": {
                "oneOf": [
                    {"$ref": "#/$defs/Dog"},
                    {
                        "type": "object",
                        "properties": {
                            "type": {"const": "cat"},
                            "meow": {"type": "boolean"},
                        },
                        "required": ["type", "meow"],
                    },
                ]
            }
        },
        "$defs": {
            "Dog": {
                "type": "object",
                "properties": {
                    "type": {"const": "dog"},
                    "bark": {"type": "boolean"},
                },
                "required": ["type", "bark"],
            }
        },
    }

    model = create_model(schema, predefined_models={"#/$defs/Dog": PredefinedDog})
    instance = model(pet={"type": "dog", "bark": True})
    assert type(instance.pet) is PredefinedDog


def test_predefined_ref_preserved_in_one_of():
    """predefined_refs must be reused inside oneOf without crashing _is_discriminated_union."""
    score_type = TypeAliasType("Score", int)
    schema = {
        "type": "object",
        "properties": {
            "result": {
                "oneOf": [
                    {"$ref": "#/$defs/Score"},
                    {"type": "null"},
                ]
            }
        },
    }

    model = create_model(schema, predefined_refs={"#/$defs/Score": score_type})
    assert model(result=42).result == 42
    assert model(result=None).result is None


def test_predefined_model_preserved_in_all_of():
    """predefined_models must be respected in single-item and multi-item allOf."""
    single_schema = {
        "type": "object",
        "properties": {
            "user": {"allOf": [{"$ref": "#/$defs/User"}]},
        },
    }
    single_model = create_model(
        single_schema, predefined_models={"#/$defs/User": PredefinedUser}
    )
    single_inst = single_model(user={"username": "bob"})
    assert type(single_inst.user) is PredefinedUser

    merged_schema = {
        "type": "object",
        "properties": {
            "user": {
                "allOf": [
                    {"$ref": "#/$defs/User"},
                    {
                        "type": "object",
                        "properties": {"role": {"type": "string"}},
                        "required": ["role"],
                    },
                ]
            }
        },
    }
    merged_model = create_model(
        merged_schema, predefined_models={"#/$defs/User": PredefinedUser}
    )
    merged_inst = merged_model(user={"username": "bob", "role": "admin"})
    assert isinstance(merged_inst.user, PredefinedUser)
    assert merged_inst.user.username == "bob"
    assert merged_inst.user.role == "admin"


def test_predefined_model_and_ref_preserved_in_list_typed_array():
    """predefined_models and predefined_refs must be reused inside list-typed arrays."""
    tag_type = TypeAliasType("Tag", str)
    schema = {
        "type": "object",
        "properties": {
            "users": {
                "type": ["array", "null"],
                "items": {"$ref": "#/$defs/User"},
            },
            "tags": {
                "type": ["array", "null"],
                "items": {"$ref": "#/$defs/Tag"},
            },
        },
        "$defs": {
            "User": {
                "type": "object",
                "properties": {"username": {"type": "string"}},
            },
            "Tag": {"type": "string"},
        },
    }

    model = create_model(
        schema,
        predefined_models={"#/$defs/User": PredefinedUser},
        predefined_refs={"#/$defs/Tag": tag_type},
    )
    instance = model(users=[{"username": "alice"}], tags=["x", "y"])
    assert type(instance.users[0]) is PredefinedUser
    assert instance.tags == ["x", "y"]
    assert model(users=None, tags=None).users is None


def test_chained_ref_alias_preserves_predefined_model_and_ref():
    """Chained $ref aliases (C -> B -> A) must check predefined_models/predefined_refs at every hop."""
    score_type = TypeAliasType("Score", int)
    schema = {
        "type": "object",
        "properties": {
            "user": {"$ref": "#/$defs/UserAlias2"},
            "nullable_user": {
                "anyOf": [{"$ref": "#/$defs/UserAlias2"}, {"type": "null"}]
            },
            "score": {"$ref": "#/$defs/ScoreAlias"},
        },
        "$defs": {
            "User": {
                "type": "object",
                "properties": {"username": {"type": "string"}},
            },
            "UserAlias1": {"$ref": "#/$defs/User"},
            "UserAlias2": {"$ref": "#/$defs/UserAlias1"},
            "ScoreAlias": {"$ref": "#/$defs/Score"},
        },
    }

    model = create_model(
        schema,
        predefined_models={"#/$defs/User": PredefinedUser},
        predefined_refs={"#/$defs/Score": score_type},
    )
    instance = model(
        user={"username": "alice"},
        nullable_user={"username": "bob"},
        score=99,
    )
    assert type(instance.user) is PredefinedUser
    assert type(instance.nullable_user) is PredefinedUser
    assert instance.score == 99

    # Top-level chained $ref to predefined model
    top_model = create_model(
        {"$ref": "#/$defs/UserAlias2", "$defs": schema["$defs"]},
        predefined_models={"#/$defs/User": PredefinedUser},
    )
    assert top_model is PredefinedUser

    # Top-level chained $ref to predefined ref
    top_ref_model = create_model(
        {"$ref": "#/$defs/ScoreAlias", "$defs": schema["$defs"]},
        predefined_refs={"#/$defs/Score": score_type},
    )
    assert top_ref_model(root=7).root == 7


# ---------------------------------------------------------------------------
# 4. Depth and node expansion limits (SchemaError instead of RecursionError)
# ---------------------------------------------------------------------------


def test_deeply_nested_schema_raises_schema_error_not_recursion_error():
    """Deeply nested schemas exceeding max_depth must raise SchemaError, not RecursionError."""
    # Build a 150-level deeply nested object schema (exceeds default max_depth=100)
    schema: dict = {"type": "string"}
    for _ in range(150):
        schema = {"type": "object", "properties": {"child": schema}}

    with pytest.raises(SchemaError, match="maximum allowed recursion depth"):
        create_model(schema)


def test_configurable_max_depth_and_recovery():
    """Custom max_depth is enforced and builder recovers cleanly after raising SchemaError."""
    builder = PydanticModelBuilder(max_depth=6)

    deep_schema: dict = {"type": "string"}
    for _ in range(10):
        deep_schema = {"type": "object", "properties": {"child": deep_schema}}

    with pytest.raises(SchemaError, match="maximum allowed recursion depth"):
        builder.create_pydantic_model(deep_schema)

    # Builder must still be usable after an error
    valid_model = builder.create_pydantic_model(
        {"type": "object", "properties": {"name": {"type": "string"}}}
    )
    assert valid_model(name="ok").name == "ok"


def test_max_nodes_limit_raises_schema_error():
    """Schemas exceeding max_nodes must raise SchemaError."""
    schema = {
        "type": "object",
        "properties": {f"f{i}": {"type": "string"} for i in range(50)},
    }

    with pytest.raises(SchemaError, match="maximum allowed node expansions"):
        create_model(schema, max_nodes=20)


def test_invalid_depth_or_node_limits_raise_value_error():
    """Invalid max_depth or max_nodes values must raise ValueError."""
    with pytest.raises(ValueError, match="max_depth"):
        PydanticModelBuilder(max_depth=0)
    with pytest.raises(ValueError, match="max_depth"):
        PydanticModelBuilder(max_depth=-5)
    with pytest.raises(ValueError, match="max_depth"):
        PydanticModelBuilder(max_depth=True)
    with pytest.raises(ValueError, match="max_nodes"):
        PydanticModelBuilder(max_nodes=0)
    with pytest.raises(ValueError, match="max_nodes"):
        PydanticModelBuilder(max_nodes=-1)
    with pytest.raises(ValueError, match="max_nodes"):
        PydanticModelBuilder(max_nodes=False)


# ---------------------------------------------------------------------------
# 5. Review regressions: inferred arrays/objects, cached chained aliases,
#    recursive nullable objects, predefined_refs alias caching, iterative refs
# ---------------------------------------------------------------------------


def test_inferred_array_preserves_predefined_models_and_refs():
    """Inferred array ({'items': {'$ref': ...}} without 'type': 'array') must preserve predefined mappings."""
    tag_type = TypeAliasType("Tag", str)
    schema = {
        "type": "object",
        "properties": {
            "users": {"items": {"$ref": "#/$defs/User"}},
            "tags": {"items": {"$ref": "#/$defs/Tag"}},
            "nested": {
                "properties": {
                    "owner": {"$ref": "#/$defs/User"},
                }
            },
        },
        "$defs": {
            "User": {
                "type": "object",
                "properties": {"username": {"type": "string"}},
            },
            "Tag": {"type": "string"},
        },
    }

    model = create_model(
        schema,
        predefined_models={"#/$defs/User": PredefinedUser},
        predefined_refs={"#/$defs/Tag": tag_type},
    )
    instance = model(
        users=[{"username": "alice"}],
        tags=["x", "y"],
        nested={"owner": {"username": "bob"}},
    )
    assert type(instance.users[0]) is PredefinedUser
    assert instance.tags == ["x", "y"]
    assert type(instance.nested.owner) is PredefinedUser


def test_inferred_array_and_duplicate_type_list_dag_completes_quickly():
    """A 30-level ['array', 'array'] $ref DAG via inferred array and standalone TypeResolver must be bounded."""
    depth = 30
    defs = {"L0": {"type": "string"}}
    for i in range(1, depth + 1):
        defs[f"L{i}"] = {
            "type": ["array", "array"],
            "items": {"$ref": f"#/$defs/L{i - 1}"},
        }

    schema = {
        "type": "object",
        "properties": {
            "inferred": {"items": {"$ref": f"#/$defs/L{depth}"}},
        },
        "$defs": defs,
    }

    start = time.monotonic()
    model = create_model(schema)
    elapsed = time.monotonic() - start
    assert elapsed < 1.0, f"inferred ['array', 'array'] DAG took too long: {elapsed:.3f}s"
    assert model(inferred=[]).inferred == []

    # Standalone TypeResolver must also deduplicate ['array', 'array'] and complete quickly
    resolver = TypeResolver()
    start = time.monotonic()
    resolved = resolver.resolve_type({"$ref": f"#/$defs/L{depth}"}, schema)
    elapsed = time.monotonic() - start
    assert elapsed < 1.0, f"standalone TypeResolver DAG took too long: {elapsed:.3f}s"
    assert resolved is not None


def test_standalone_type_resolver_max_nodes_enforced():
    """Standalone TypeResolver enforces max_nodes against exponential type-list fanout."""
    depth = 15
    defs = {"L0": {"type": "string"}}
    for i in range(1, depth + 1):
        defs[f"L{i}"] = {
            "type": ["array", "string"],
            "items": {"$ref": f"#/$defs/L{i - 1}"},
        }
    root_schema = {"$defs": defs}
    resolver = TypeResolver(max_nodes=10)
    with pytest.raises(SchemaError, match="maximum allowed node expansions"):
        resolver.resolve_type({"$ref": f"#/$defs/L{depth}"}, root_schema)


def test_cached_chained_ref_alias_in_all_of():
    """A cached chained $ref alias (Alias -> Target) must preserve Target properties in allOf."""
    schema = {
        "type": "object",
        "properties": {
            "first": {"$ref": "#/$defs/Alias"},
            "combined": {
                "allOf": [
                    {"$ref": "#/$defs/Alias"},
                    {
                        "type": "object",
                        "properties": {"extra": {"type": "integer"}},
                        "required": ["extra"],
                    },
                ]
            },
        },
        "$defs": {
            "Target": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
            "Alias": {"$ref": "#/$defs/Target"},
        },
    }

    model = create_model(schema)
    instance = model(first={"name": "a"}, combined={"name": "b", "extra": 42})
    assert instance.first.name == "a"
    assert instance.combined.name == "b"
    assert instance.combined.extra == 42


def test_cached_chained_ref_alias_in_discriminated_one_of():
    """A cached chained $ref alias (Alias -> Target) must still work in discriminated oneOf."""
    schema = {
        "type": "object",
        "properties": {
            "first_a": {"$ref": "#/$defs/AliasA"},
            "choice": {
                "oneOf": [
                    {"$ref": "#/$defs/AliasA"},
                    {"$ref": "#/$defs/AliasB"},
                ]
            },
        },
        "$defs": {
            "TargetA": {
                "type": "object",
                "properties": {
                    "type": {"const": "a"},
                    "val": {"type": "string"},
                },
                "required": ["type", "val"],
            },
            "TargetB": {
                "type": "object",
                "properties": {
                    "type": {"const": "b"},
                    "num": {"type": "integer"},
                },
                "required": ["type", "num"],
            },
            "AliasA": {"$ref": "#/$defs/TargetA"},
            "AliasB": {"$ref": "#/$defs/TargetB"},
        },
    }

    model = create_model(schema)
    inst_a = model(
        first_a={"type": "a", "val": "hello"},
        choice={"type": "a", "val": "world"},
    )
    assert inst_a.choice.root.type == "a"
    assert inst_a.choice.root.val == "world"

    inst_b = model(
        first_a={"type": "a", "val": "hello"},
        choice={"type": "b", "num": 7},
    )
    assert inst_b.choice.root.type == "b"
    assert inst_b.choice.root.num == 7


def test_recursive_nullable_object_rebuilds_with_typed_self_reference():
    """Recursive type: ['object', 'null'] must rebuild to Optional[Node], not Any."""
    schema = {
        "type": "object",
        "properties": {
            "head": {"$ref": "#/$defs/NullableNode"},
        },
        "$defs": {
            "NullableNode": {
                "type": ["object", "null"],
                "properties": {
                    "value": {"type": "string"},
                    "next": {"$ref": "#/$defs/NullableNode"},
                },
                "required": ["value"],
            }
        },
    }

    model = create_model(schema)
    assert model.__pydantic_complete__
    instance = model(head={"value": "a", "next": {"value": "b", "next": None}})
    assert instance.head.value == "a"
    assert instance.head.next.value == "b"
    assert instance.head.next.next is None


def test_predefined_ref_top_level_alias_reuses_root_model_cache():
    """Top-level predefined_refs alias must reuse _predefined_ref_root_models keyed by terminal_ref."""
    score_type = TypeAliasType("Score", int)
    builder = PydanticModelBuilder(predefined_refs={"#/$defs/Score": score_type})
    defs = {
        "ScoreAlias": {"$ref": "#/$defs/Score"},
    }

    m1 = builder.create_pydantic_model({"$ref": "#/$defs/Score"})
    m2 = builder.create_pydantic_model({"$ref": "#/$defs/ScoreAlias", "$defs": defs})
    assert m1 is m2
    assert m2(root=5).root == 5
    # _model_cache must remain clean (only predefined_models) after build scope exits
    assert "#/$defs/ScoreAlias" not in builder._model_cache
    assert "#/$defs/Score" not in builder._model_cache


def test_reference_resolver_long_non_circular_chain_raises_schema_error():
    """ReferenceResolver.resolve_ref must be iterative and raise SchemaError on >1000-hop chains."""
    chain_len = 1200
    defs = {"N0": {"type": "string"}}
    for i in range(1, chain_len + 1):
        defs[f"N{i}"] = {"$ref": f"#/$defs/N{i - 1}"}
    root_schema = {"$defs": defs}

    resolver = ReferenceResolver(max_depth=100)
    with pytest.raises(SchemaError, match="maximum allowed recursion depth"):
        resolver.resolve_ref(f"#/$defs/N{chain_len}", {}, root_schema)
