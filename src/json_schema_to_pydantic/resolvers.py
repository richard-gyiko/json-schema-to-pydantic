from datetime import date, datetime, time
from typing import Any, List, Literal, Optional, Set, Union
from uuid import UUID

from pydantic import AnyUrl

from .exceptions import ReferenceError, SchemaError, TypeError
from .interfaces import IReferenceResolver, ITypeResolver


class TypeResolver(ITypeResolver):
    """Resolves JSON Schema types to Pydantic types"""

    def __init__(
        self,
        reference_resolver: Optional[IReferenceResolver] = None,
        max_depth: int = 100,
        max_nodes: int = 10_000,
    ):
        self.reference_resolver = reference_resolver
        self.max_depth = max_depth
        self.max_nodes = max_nodes

    def resolve_type(
        self,
        schema: dict,
        root_schema: dict,
        allow_undefined_array_items: bool = False,
        allow_undefined_type: bool = False,
        populate_by_name: bool = False,
        _depth: int = 0,
        _active_refs: Optional[Set[str]] = None,
        _node_budget: Optional[List[int]] = None,
    ) -> Any:
        """Get the Pydantic field type for a JSON schema field."""
        if not isinstance(schema, dict):
            raise TypeError(f"Invalid schema: expected dict, got {type(schema)}")

        if _node_budget is None:
            _node_budget = [0]
        _node_budget[0] += 1
        if _node_budget[0] > self.max_nodes:
            raise SchemaError(
                f"Schema exceeds maximum allowed node expansions ({self.max_nodes})"
            )

        if _depth >= self.max_depth:
            raise SchemaError(
                f"Schema exceeds maximum allowed recursion depth ({self.max_depth})"
            )

        if _active_refs is None:
            _active_refs = set()

        # Handle references first
        if "$ref" in schema:
            ref = schema["$ref"]
            if ref in _active_refs:
                raise ReferenceError(f"Circular reference detected: {ref}")
            _active_refs = _active_refs | {ref}
            resolver = self.reference_resolver or ReferenceResolver(max_depth=self.max_depth)
            schema = resolver.resolve_ref(ref, schema, root_schema)

        if "const" in schema:
            if schema["const"] is None:
                return type(None)
            return Literal[schema["const"]]

        if schema.get("type") == "null":
            return type(None)

        # Handle array of types (e.g. ["string", "null"])
        if isinstance(schema.get("type"), list):
            types = []
            for t in schema["type"]:
                if t not in types:
                    types.append(t)
            if len(types) == 0:
                raise TypeError("Type list cannot be empty")
            if "null" in types:
                other_types = [t for t in types if t != "null"]
                if len(other_types) == 0:
                    # Only null: {"type": ["null"]}
                    return type(None)
                elif len(other_types) == 1:
                    return Optional[
                        self.resolve_type(
                            schema={**schema, **{"type": other_types[0]}},
                            root_schema=root_schema,
                            allow_undefined_array_items=allow_undefined_array_items,
                            allow_undefined_type=allow_undefined_type,
                            populate_by_name=populate_by_name,
                            _depth=_depth + 1,
                            _active_refs=_active_refs,
                            _node_budget=_node_budget,
                        )
                    ]
                else:
                    # Multiple types with null: Union[type1, type2, ...] | None
                    resolved_types = [
                        self.resolve_type(
                            schema={**schema, **{"type": t}},
                            root_schema=root_schema,
                            allow_undefined_array_items=allow_undefined_array_items,
                            allow_undefined_type=allow_undefined_type,
                            populate_by_name=populate_by_name,
                            _depth=_depth + 1,
                            _active_refs=_active_refs,
                            _node_budget=_node_budget,
                        )
                        for t in other_types
                    ]
                    return Optional[Union[tuple(resolved_types)]]
            else:
                # No null in types
                if len(types) == 1:
                    # Single type in array: {"type": ["string"]}
                    return self.resolve_type(
                        schema={**schema, **{"type": types[0]}},
                        root_schema=root_schema,
                        allow_undefined_array_items=allow_undefined_array_items,
                        allow_undefined_type=allow_undefined_type,
                        populate_by_name=populate_by_name,
                        _depth=_depth + 1,
                        _active_refs=_active_refs,
                        _node_budget=_node_budget,
                    )
                else:
                    # Multiple types without null: Union[type1, type2, ...]
                    resolved_types = [
                        self.resolve_type(
                            schema={**schema, **{"type": t}},
                            root_schema=root_schema,
                            allow_undefined_array_items=allow_undefined_array_items,
                            allow_undefined_type=allow_undefined_type,
                            populate_by_name=populate_by_name,
                            _depth=_depth + 1,
                            _active_refs=_active_refs,
                            _node_budget=_node_budget,
                        )
                        for t in types
                    ]
                    return Union[tuple(resolved_types)]

        if "enum" in schema:
            if not schema["enum"]:
                raise TypeError("Enum must have at least one value")
            return Literal[tuple(schema["enum"])]

        # Infer type if not explicitly specified
        schema_type = schema.get("type")
        if not schema_type:
            # Infer type based on schema structure
            if "properties" in schema:
                schema_type = "object"
            elif "items" in schema:
                schema_type = "array"
            elif allow_undefined_type:
                schema_type = "anyType"
            else:
                raise TypeError("Schema must specify a type. Set allow_undefined_type=True to infer Any type for schemas without explicit types.")

        if schema_type == "array":
            items_schema = schema.get("items")
            if not items_schema:
                if allow_undefined_array_items:
                    return List[Any]  # Allow any type if items are not defined
                else:
                    raise TypeError("Array type must specify 'items' schema")

            # Handle references in array items
            next_active_refs = _active_refs
            if isinstance(items_schema, dict) and "$ref" in items_schema:
                item_ref = items_schema["$ref"]
                if item_ref in next_active_refs:
                    raise ReferenceError(f"Circular reference detected: {item_ref}")
                next_active_refs = next_active_refs | {item_ref}
                resolver = self.reference_resolver or ReferenceResolver(max_depth=self.max_depth)
                items_schema = resolver.resolve_ref(
                    item_ref, items_schema, root_schema
                )

            item_type = self.resolve_type(
                schema=items_schema,
                root_schema=root_schema,
                allow_undefined_array_items=allow_undefined_array_items,
                allow_undefined_type=allow_undefined_type,
                populate_by_name=populate_by_name,
                _depth=_depth + 1,
                _active_refs=next_active_refs,
                _node_budget=_node_budget,
            )
            if schema.get("uniqueItems", False):
                return Set[item_type]
            return List[item_type]

        # Handle format for string types
        if schema_type == "string" and "format" in schema:
            format_type = schema["format"]
            format_map = {
                "date-time": datetime,
                "date": date,
                "time": time,
                "email": str,
                "uri": AnyUrl,
                "uuid": UUID,
            }
            return format_map.get(format_type, str)

        if schema_type == "anyType":
            return Any

        type_map = {
            "string": str,
            "integer": int,
            "number": float,
            "boolean": bool,
            "object": dict,  # Will be replaced with actual model in builder
        }

        return type_map.get(schema_type, str)


class ReferenceResolver(IReferenceResolver):
    """Resolves JSON Schema references"""

    def __init__(self, max_depth: int = 100):
        self.max_depth = max_depth

    def resolve_pointer(self, ref: str, root_schema: dict) -> Any:
        """Resolve a single local JSON Pointer without following chained $ref targets."""
        if not isinstance(ref, str) or not ref.startswith("#"):
            raise ReferenceError("Only local references (#/...) are supported")

        # Split the reference path and navigate through the schema
        path = ref.split("/")[1:]  # Remove the '#' and split
        current = root_schema

        # Navigate through the schema
        for part in path:
            # Handle JSON Pointer escaping
            part = part.replace("~1", "/").replace("~0", "~")
            try:
                if not isinstance(current, dict):
                    raise ReferenceError(f"Invalid reference path: {ref}")
                current = current[part]
            except KeyError:
                raise ReferenceError(f"Invalid reference path: {ref}")

        return current

    def resolve_ref(self, ref: str, schema: dict, root_schema: dict) -> Any:
        """Resolve a JSON Schema $ref iteratively, following chained $refs."""
        visited: Set[str] = set()
        current_ref = ref
        depth = 0

        while True:
            if not isinstance(current_ref, str) or not current_ref.startswith("#"):
                raise ReferenceError("Only local references (#/...) are supported")

            if current_ref in visited:
                raise ReferenceError(f"Circular reference detected: {current_ref}")

            if depth >= self.max_depth:
                raise SchemaError(
                    f"Schema exceeds maximum allowed recursion depth ({self.max_depth})"
                )

            visited.add(current_ref)
            depth += 1

            current = self.resolve_pointer(current_ref, root_schema)
            if isinstance(current, dict) and "$ref" in current:
                current_ref = current["$ref"]
                continue

            return current
