from contextlib import nullcontext
import inspect
from typing import Annotated, Any, Callable, Dict, Iterable, List, Literal, Optional, Type, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    RootModel,
    create_model,
)

from .exceptions import CombinerError, ReferenceError
from .interfaces import (
    ICombinerHandler,
    IConstraintBuilder,
    IReferenceResolver,
    ITypeResolver,
)


class CombinerHandler(ICombinerHandler):
    """Handles JSON Schema combiners (allOf, anyOf, oneOf)"""

    def __init__(
        self,
        type_resolver: ITypeResolver,
        constraint_builder: IConstraintBuilder,
        reference_resolver: IReferenceResolver,
        recursive_field_builder: Callable,
        field_info_builder: Callable,
        name_sanitizer: Callable,
        model_registrar: Optional[Callable[[Type[BaseModel]], None]] = None,
        ref_resolver_callback: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
        ref_building_context: Optional[Callable[[Iterable[str]], Any]] = None,
        model_cacher: Optional[Callable[[str, Type[BaseModel]], None]] = None,
        node_budget_hook: Optional[Callable[[], None]] = None,
    ):
        # Store injected dependencies
        self.type_resolver = type_resolver
        self.constraint_builder = constraint_builder
        self.reference_resolver = reference_resolver
        # Store callbacks for recursive building
        self.recursive_field_builder = recursive_field_builder
        self.field_info_builder = field_info_builder
        self.name_sanitizer = name_sanitizer
        self.model_registrar = model_registrar
        self.ref_resolver_callback = ref_resolver_callback
        self.ref_building_context = ref_building_context
        self.model_cacher = model_cacher
        self.node_budget_hook = node_budget_hook
        self._recursive_builder_supports_apply_constraints = (
            self._check_supports_apply_constraints(recursive_field_builder)
        )

    def _charge_node(self) -> None:
        if self.node_budget_hook is not None:
            self.node_budget_hook()

    @staticmethod
    def _check_supports_apply_constraints(callback: Callable) -> bool:
        try:
            params = inspect.signature(callback).parameters
        except (TypeError, ValueError):
            return False
        return "apply_constraints" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )

    def _build_field_type(
        self,
        schema: Dict[str, Any],
        root_schema: Dict[str, Any],
        allow_undefined_array_items: bool,
        allow_undefined_type: bool,
        populate_by_name: bool,
        *,
        apply_constraints: bool,
    ) -> Any:
        if self._recursive_builder_supports_apply_constraints:
            return self.recursive_field_builder(
                schema,
                root_schema,
                allow_undefined_array_items,
                allow_undefined_type,
                populate_by_name,
                apply_constraints=apply_constraints,
            )
        return self.recursive_field_builder(
            schema,
            root_schema,
            allow_undefined_array_items,
            allow_undefined_type,
            populate_by_name,
        )

    def handle_all_of(
        self,
        schemas: List[Dict[str, Any]],
        root_schema: Dict[str, Any],
        allow_undefined_array_items: bool = False,
        allow_undefined_type: bool = False,
        populate_by_name: bool = False,
    ) -> Any:
        """Combines multiple schemas with AND logic."""
        if not schemas:
            raise CombinerError("allOf must contain at least one schema")

        merged_properties = {}
        required_fields = set()
        predefined_bases: List[Type[BaseModel]] = []

        for schema in schemas:
            self._charge_node()
            if not isinstance(schema, dict):
                raise CombinerError(f"Invalid schema in allOf: {schema}")

            # Resolve top-level $ref
            if "$ref" in schema:
                if self.ref_resolver_callback is not None:
                    res = self.ref_resolver_callback(schema["$ref"], root_schema)
                    if res.is_building:
                        raise ReferenceError(
                            f"Circular reference detected: {res.terminal_ref}"
                        )
                    if res.is_predefined:
                        if res.is_predefined_ref:
                            if len(schemas) == 1:
                                return res.value
                            raise CombinerError(
                                f"Cannot merge non-object predefined ref '{res.terminal_ref}' in allOf"
                            )
                        if isinstance(res.value, type) and issubclass(res.value, BaseModel):
                            if len(schemas) == 1:
                                return res.value
                            if res.value not in predefined_bases:
                                predefined_bases.append(res.value)
                            continue
                    if res.schema is not None:
                        schema = res.schema
                    else:
                        schema = self.reference_resolver.resolve_ref(
                            res.terminal_ref, schema, root_schema
                        )
                else:
                    schema = self.reference_resolver.resolve_ref(
                        schema["$ref"], schema, root_schema
                    )

            properties = schema.get("properties", {})
            required = schema.get("required", [])

            for prop_name, prop_schema in properties.items():
                if prop_name in merged_properties:
                    # Merge constraints for existing property using the injected constraint_builder
                    merged_properties[prop_name] = (
                        self.constraint_builder.merge_constraints(
                            merged_properties[prop_name], prop_schema
                        )
                    )
                else:
                    merged_properties[prop_name] = prop_schema

            required_fields.update(required)

        # Build field definitions using the callbacks
        field_definitions = {}
        for name, prop_schema in merged_properties.items():
            sanitized_name, alias = self.name_sanitizer(name, set(merged_properties))
            field_type = self._build_field_type(
                prop_schema,
                root_schema,
                allow_undefined_array_items,
                allow_undefined_type,
                populate_by_name,
                apply_constraints=False,
            )
            field_info = self.field_info_builder(prop_schema, name in required_fields, alias=alias)
            field_definitions[sanitized_name] = (field_type, field_info)

        if predefined_bases:
            if len(predefined_bases) == 1 and not field_definitions:
                return predefined_bases[0]

            class AllOfBase(*predefined_bases):  # type: ignore[misc]
                model_config = ConfigDict(
                    extra="forbid", populate_by_name=populate_by_name
                )

            model = create_model(
                "AllOfModel",
                __base__=AllOfBase,
                **field_definitions,
            )
        else:
            model = create_model(
                "AllOfModel",
                __config__=ConfigDict(extra="forbid", populate_by_name=populate_by_name),
                **field_definitions,
            )
        if self.model_registrar is not None:
            self.model_registrar(model)
        return model

    def handle_any_of(
        self,
        schemas: List[Dict[str, Any]],
        root_schema: Dict[str, Any],
        allow_undefined_array_items: bool = False,
        allow_undefined_type: bool = False,
        populate_by_name: bool = False,
    ) -> Any:
        """Allows validation against any of the given schemas."""
        if not schemas:
            raise CombinerError("anyOf must contain at least one schema")

        possible_types = []
        for schema in schemas:
            if not isinstance(schema, dict):
                raise CombinerError(f"Invalid schema in anyOf: {schema}")

            # Let recursive_field_builder handle $ref resolution so caching,
            # cycle detection, predefined models/refs, and depth limits apply.
            resolved_type = self.recursive_field_builder(
                schema,
                root_schema,
                allow_undefined_array_items,
                allow_undefined_type,
                populate_by_name,
            )
            possible_types.append(resolved_type)

        return Union[tuple(possible_types)]

    def handle_one_of(
        self,
        schemas: List[Dict[str, Any]],
        root_schema: Dict[str, Any],
        allow_undefined_array_items: bool = False,
        allow_undefined_type: bool = False,
        populate_by_name: bool = False,
    ) -> Any:
        """
        Handles oneOf schema combiner with support for multiple patterns:
        - Const/literal unions: {"oneOf": [{"const": "a"}, {"const": "b"}]}
        - Simple type unions: {"oneOf": [{"type": "integer"}, {"type": "string"}]}
        - Discriminated unions: objects with a "type" const property
        - General unions: fallback to Union type for any other schemas
        """
        if not schemas:
            raise CombinerError("oneOf must contain at least one schema")

        # Check for const/literal union pattern
        # Example: {"oneOf": [{"const": "a"}, {"const": "b"}]}
        if all(isinstance(s, dict) and "const" in s for s in schemas):
            const_values = tuple(s["const"] for s in schemas)
            # Only use Literal if all const values are valid Literal types
            # (str, int, bool, bytes, None, Enum members)
            if all(
                isinstance(v, (str, int, bool, bytes, type(None))) for v in const_values
            ):
                return Literal[const_values]
            # Fall through to general union handling for complex const types

        # Check for discriminated union pattern (objects with type const)
        if self._is_discriminated_union(schemas, root_schema):
            return self._handle_discriminated_union(
                schemas,
                root_schema,
                allow_undefined_array_items,
                allow_undefined_type,
                populate_by_name,
            )

        # Fallback: treat as general union (like anyOf)
        # This handles simple type unions, refs without discriminators, and mixed schemas
        return self._handle_union(
            schemas,
            root_schema,
            allow_undefined_array_items,
            allow_undefined_type,
            populate_by_name,
        )

    def _is_discriminated_union(
        self, schemas: List[Dict[str, Any]], root_schema: Dict[str, Any]
    ) -> bool:
        """Check if all schemas are objects with a type const discriminator."""
        for schema in schemas:
            if not isinstance(schema, dict):
                return False

            # Resolve $ref if present
            resolved = schema
            if "$ref" in schema:
                if self.ref_resolver_callback is not None:
                    res = self.ref_resolver_callback(schema["$ref"], root_schema)
                    # Predefined models/refs and recursive in-progress refs must
                    # go through _handle_union -> recursive_field_builder so
                    # predefined types and ForwardRefs are preserved.
                    if res.is_predefined or res.is_building:
                        return False
                    if res.schema is not None:
                        resolved = res.schema
                    else:
                        resolved = self.reference_resolver.resolve_ref(
                            res.terminal_ref, schema, root_schema
                        )
                else:
                    resolved = self.reference_resolver.resolve_ref(
                        schema["$ref"], schema, root_schema
                    )

            if not isinstance(resolved, dict):
                return False

            # Must have properties with a type const
            properties = resolved.get("properties", {})
            type_prop = properties.get("type", {})
            if not isinstance(type_prop, dict) or "const" not in type_prop:
                return False

        return True

    def _handle_discriminated_union(
        self,
        schemas: List[Dict[str, Any]],
        root_schema: Dict[str, Any],
        allow_undefined_array_items: bool,
        allow_undefined_type: bool,
        populate_by_name: bool,
    ) -> Type[BaseModel]:
        """Handle oneOf with discriminated union pattern (objects with type const)."""
        variant_models = {}

        for variant_schema in schemas:
            self._charge_node()
            if not isinstance(variant_schema, dict):
                raise CombinerError(f"Invalid schema in oneOf: {variant_schema}")

            # Resolve $ref if present at the variant level
            ref_path = None
            ref_chain: List[str] = []
            if "$ref" in variant_schema:
                ref_path = variant_schema["$ref"]
                if self.ref_resolver_callback is not None:
                    res = self.ref_resolver_callback(ref_path, root_schema)
                    ref_chain = res.ref_chain
                    if (
                        res.hit
                        and not res.is_building
                        and isinstance(res.value, type)
                        and issubclass(res.value, BaseModel)
                    ):
                        resolved = self.reference_resolver.resolve_ref(
                            res.terminal_ref, variant_schema, root_schema
                        )
                        type_const = resolved.get("properties", {}).get("type", {}).get("const")
                        variant_models[type_const] = res.value
                        continue
                    variant_schema = (
                        res.schema
                        if res.schema is not None
                        else self.reference_resolver.resolve_ref(
                            res.terminal_ref, variant_schema, root_schema
                        )
                    )
                else:
                    variant_schema = self.reference_resolver.resolve_ref(
                        ref_path, variant_schema, root_schema
                    )

            properties = variant_schema.get("properties", {})
            type_const = properties.get("type", {}).get("const")

            # Create field definitions for this variant
            fields = {}
            required = variant_schema.get("required", [])

            building_ctx = (
                self.ref_building_context(ref_chain or [ref_path])
                if ref_path and self.ref_building_context is not None
                else nullcontext()
            )
            with building_ctx:
                for name, prop_schema in properties.items():
                    if name == "type":
                        description = prop_schema.get("description")
                        fields[name] = (
                            Literal[type_const],
                            Field(default=type_const, description=description),
                        )
                    elif "oneOf" in prop_schema:
                        sanitized_name, alias = self.name_sanitizer(name, set(properties))
                        field_type = self._build_field_type(
                            prop_schema,
                            root_schema,
                            allow_undefined_array_items,
                            allow_undefined_type,
                            populate_by_name,
                            apply_constraints=False,
                        )
                        field_info = self.field_info_builder(
                            prop_schema, name in required, alias=alias
                        )
                        fields[sanitized_name] = (field_type, field_info)
                    elif name != "type":
                        sanitized_name, alias = self.name_sanitizer(name, set(properties))
                        field_type = self._build_field_type(
                            prop_schema,
                            root_schema,
                            allow_undefined_array_items,
                            allow_undefined_type,
                            populate_by_name,
                            apply_constraints=False,
                        )
                        field_info = self.field_info_builder(
                            prop_schema, name in required, alias=alias
                        )
                        fields[sanitized_name] = (field_type, field_info)

                # Use the name from the $ref if available, otherwise generate one
                if ref_path:
                    model_name = ref_path.split("/")[-1]
                else:
                    model_name = f"Variant_{type_const}"

                variant_model = create_model(
                    model_name,
                    __config__=ConfigDict(extra="forbid", populate_by_name=populate_by_name),
                    **fields,
                )
            if ref_path and self.model_cacher is not None:
                for cached_ref in ref_chain or [ref_path]:
                    self.model_cacher(cached_ref, variant_model)
            if self.model_registrar is not None:
                self.model_registrar(variant_model)
            variant_models[type_const] = variant_model

        # Always wrap in RootModel for consistent access pattern
        if len(variant_models) == 1:
            root_model = RootModel[list(variant_models.values())[0]]
        else:
            union_type = Annotated[
                Union[tuple(variant_models.values())],
                Discriminator(discriminator="type"),
            ]
            root_model = RootModel[union_type]
        if self.model_registrar is not None:
            self.model_registrar(root_model)
        return root_model

    def _handle_union(
        self,
        schemas: List[Dict[str, Any]],
        root_schema: Dict[str, Any],
        allow_undefined_array_items: bool,
        allow_undefined_type: bool,
        populate_by_name: bool,
    ) -> Any:
        """Handle oneOf as a union type (like anyOf)."""
        possible_types = []
        for schema in schemas:
            if not isinstance(schema, dict):
                raise CombinerError(f"Invalid schema in oneOf: {schema}")

            # Let recursive_field_builder handle $ref resolution
            resolved_type = self.recursive_field_builder(
                schema,
                root_schema,
                allow_undefined_array_items,
                allow_undefined_type,
                populate_by_name,
            )
            possible_types.append(resolved_type)

        return Union[tuple(possible_types)]
