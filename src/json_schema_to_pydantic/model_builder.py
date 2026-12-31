from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import (
    Annotated,
    Any,
    Dict,
    ForwardRef,
    Iterable,
    Iterator,
    List,
    Optional,
    Set,
    Type,
    TypeVar,
    Union,
    get_args,
)

from pydantic import BaseModel, ConfigDict, Field, RootModel, TypeAdapter, create_model

from . import SchemaError
from .builders import ConstraintBuilder
from .exceptions import ReferenceError
from .handlers import CombinerHandler
from .interfaces import IModelBuilder
from .resolvers import ReferenceResolver, TypeResolver

T = TypeVar("T", bound=BaseModel)


@dataclass
class _RefResolution:
    """Outcome of hop-by-hop $ref chain resolution."""

    hit: bool
    terminal_ref: str
    ref_chain: List[str] = field(default_factory=list)
    value: Any = None
    schema: Optional[Dict[str, Any]] = None
    is_predefined_ref: bool = False
    is_predefined: bool = False
    is_building: bool = False


class PydanticModelBuilder(IModelBuilder[T]):
    """Creates Pydantic models from JSON Schema definitions"""

    # Standard JSON Schema properties for fields
    STANDARD_FIELD_PROPERTIES = {
        "type",
        "format",
        "description",
        "default",
        "title",
        "examples",
        "const",
        "enum",
        "multipleOf",
        "maximum",
        "exclusiveMaximum",
        "minimum",
        "exclusiveMinimum",
        "maxLength",
        "minLength",
        "pattern",
        "items",
        "additionalItems",
        "maxItems",
        "minItems",
        "uniqueItems",
        "properties",
        "additionalProperties",
        "required",
        "patternProperties",
        "dependencies",
        "propertyNames",
        "if",
        "then",
        "else",
        "allOf",
        "anyOf",
        "oneOf",
        "not",
        "$ref",
        "$defs",
        "definitions",
    }

    # Standard JSON Schema properties for models
    STANDARD_MODEL_PROPERTIES = {
        "type",
        "title",
        "description",
        "properties",
        "required",
        "additionalProperties",
        "patternProperties",
        "dependencies",
        "propertyNames",
        "if",
        "then",
        "else",
        "allOf",
        "anyOf",
        "oneOf",
        "not",
        "$ref",
        "$defs",
        "definitions",
        "$schema",
        "$id",
        "$comment",
        "items",
        "minItems",
        "maxItems",
        "uniqueItems",
    }

    def __init__(
        self,
        base_model_type: Type[T] = BaseModel,
        predefined_models: Optional[Dict[str, Type[BaseModel]]] = None,
        predefined_refs: Optional[Dict[str, Any]] = None,
        max_depth: int = 100,
        max_nodes: int = 10_000,
    ):
        if isinstance(max_depth, bool) or not isinstance(max_depth, int) or max_depth < 1:
            raise ValueError("max_depth must be a positive integer")
        if isinstance(max_nodes, bool) or not isinstance(max_nodes, int) or max_nodes < 1:
            raise ValueError("max_nodes must be a positive integer")
        self.max_depth = max_depth
        self.max_nodes = max_nodes
        self._current_depth: int = 0
        self._node_count: int = 0

        # Instantiate resolvers and builders directly
        self.reference_resolver = ReferenceResolver(max_depth=self.max_depth)
        self.type_resolver = TypeResolver(
            reference_resolver=self.reference_resolver,
            max_depth=self.max_depth,
            max_nodes=self.max_nodes,
        )
        self.constraint_builder = ConstraintBuilder()
        # Pass resolvers and method references as callbacks to CombinerHandler
        self.combiner_handler = CombinerHandler(
            type_resolver=self.type_resolver,
            constraint_builder=self.constraint_builder,
            reference_resolver=self.reference_resolver,
            recursive_field_builder=self._get_field_type,
            field_info_builder=self._build_field_info,
            name_sanitizer=self._sanitize_field_name,
            model_registrar=self._register_model_for_rebuild,
            ref_resolver_callback=self._resolve_ref_chain,
            ref_building_context=self._building_ref_context,
            model_cacher=self._cache_built_model,
            node_budget_hook=self._charge_node,
        )
        self.base_model_type = base_model_type
        validated_predefined_models = self._validate_predefined_models(
            predefined_models,
            base_model_type=self.base_model_type,
        )
        validated_predefined_refs = self._validate_predefined_refs(predefined_refs)
        overlapping_refs = set(validated_predefined_models).intersection(validated_predefined_refs)
        if overlapping_refs:
            overlap_list = ", ".join(sorted(overlapping_refs))
            raise ValueError(
                "Duplicate predefined refs found in both predefined_models and predefined_refs: "
                f"{overlap_list}. Use only one mapping per ref."
            )
        # Store immutable predefined mappings separately from per-build state
        self._predefined_models: Dict[str, Type[BaseModel]] = dict(validated_predefined_models)
        self._predefined_refs: Dict[str, Any] = dict(validated_predefined_refs)
        self._predefined_ref_root_models: Dict[str, Type[BaseModel]] = {}
        self._build_depth: int = 0
        # Track models being built to handle recursive references (reset per top-level build)
        self._model_cache: Dict[str, Type[BaseModel]] = {}
        self._ref_type_cache: Dict[str, Any] = {}
        self._building_models: Set[str] = set()
        self._resolved_ref_types: Dict[str, Any] = {}
        self._models_to_rebuild: Set[Type[BaseModel]] = set()
        self._forward_ref_names: Dict[str, str] = {}
        self._forward_ref_counter: int = 0
        self._reset_build_state()

    def _reset_build_state(self) -> None:
        """Reset all per-build state, re-seeding caches from predefined mappings."""
        self._model_cache = dict(self._predefined_models)
        self._ref_type_cache = dict(self._predefined_refs)
        self._building_models = set()
        self._resolved_ref_types = {}
        self._models_to_rebuild = set()
        self._forward_ref_names = {}
        self._forward_ref_counter = 0
        self._current_depth = 0
        self._node_count = 0

    @contextmanager
    def _build_scope(self) -> Iterator[None]:
        """Isolate per-build state across top-level create_pydantic_model() calls."""
        is_top_level = self._build_depth == 0
        if is_top_level:
            self._reset_build_state()
        self._build_depth += 1
        try:
            yield
        finally:
            self._build_depth -= 1
            if is_top_level:
                self._reset_build_state()

    def _charge_node(self) -> None:
        """Increment visited node counter and enforce max_nodes budget."""
        self._node_count += 1
        if self._node_count > self.max_nodes:
            raise SchemaError(
                f"Schema exceeds maximum allowed node expansions ({self.max_nodes})"
            )

    @contextmanager
    def _enter_schema_node(self):
        """Track schema recursion depth and total node expansions."""
        if self._current_depth == 0 and self._build_depth == 0:
            self._node_count = 0
        self._charge_node()
        if self._current_depth >= self.max_depth:
            raise SchemaError(
                f"Schema exceeds maximum allowed recursion depth ({self.max_depth})"
            )
        self._current_depth += 1
        try:
            yield
        finally:
            self._current_depth -= 1

    @contextmanager
    def _building_ref_context(self, refs: Iterable[str]):
        """Mark refs as in-progress while building and always discard on exit."""
        added = [r for r in refs if r not in self._building_models]
        for r in added:
            self._building_models.add(r)
        try:
            yield
        finally:
            for r in added:
                self._building_models.discard(r)

    def _cache_built_model(self, ref: str, model: Type[BaseModel]) -> None:
        """Store a dynamically constructed model in the builder caches."""
        self._model_cache[ref] = model
        self._resolved_ref_types[ref] = model

    def _resolve_ref_chain(
        self, start_ref: str, root_schema: Dict[str, Any]
    ) -> _RefResolution:
        """Follow a $ref chain hop-by-hop, checking caches/predefined mappings at each hop."""
        visited: List[str] = []
        visited_set: Set[str] = set()
        current_ref = start_ref

        while True:
            if not isinstance(current_ref, str) or not current_ref.startswith("#"):
                raise ReferenceError("Only local references (#/...) are supported")

            if current_ref in visited_set:
                raise ReferenceError(f"Circular reference detected: {current_ref}")

            self._charge_node()
            if len(visited) >= self.max_depth:
                raise SchemaError(
                    f"Schema exceeds maximum allowed recursion depth ({self.max_depth})"
                )

            if current_ref in self._ref_type_cache:
                return _RefResolution(
                    hit=True,
                    terminal_ref=current_ref,
                    ref_chain=visited + [current_ref],
                    value=self._ref_type_cache[current_ref],
                    is_predefined_ref=True,
                    is_predefined=current_ref in self._predefined_refs,
                )

            if current_ref in self._building_models:
                if current_ref in self._model_cache:
                    return _RefResolution(
                        hit=True,
                        terminal_ref=current_ref,
                        ref_chain=visited + [current_ref],
                        value=self._model_cache[current_ref],
                        is_building=True,
                        is_predefined=current_ref in self._predefined_models,
                    )
                return _RefResolution(
                    hit=True,
                    terminal_ref=current_ref,
                    ref_chain=visited + [current_ref],
                    value=self._get_forward_ref(current_ref),
                    is_building=True,
                )

            if current_ref in self._model_cache:
                value = self._model_cache[current_ref]
                is_predefined = current_ref in self._predefined_models
                return _RefResolution(
                    hit=True,
                    terminal_ref=current_ref,
                    ref_chain=visited + [current_ref],
                    value=value,
                    is_predefined=is_predefined,
                )

            if current_ref in self._resolved_ref_types:
                return _RefResolution(
                    hit=True,
                    terminal_ref=current_ref,
                    ref_chain=visited + [current_ref],
                    value=self._resolved_ref_types[current_ref],
                )

            visited.append(current_ref)
            visited_set.add(current_ref)

            target = self.reference_resolver.resolve_pointer(current_ref, root_schema)
            if isinstance(target, dict) and "$ref" in target:
                current_ref = target["$ref"]
                continue

            if not isinstance(target, dict):
                raise ReferenceError(
                    f"Resolved reference '{current_ref}' must be a schema object, got {type(target).__name__}"
                )

            return _RefResolution(
                hit=False,
                terminal_ref=current_ref,
                ref_chain=visited,
                schema=target,
            )

    def _get_forward_ref(self, ref: str) -> ForwardRef:
        """Return a safe, generated ForwardRef placeholder for an in-progress $ref."""
        placeholder = self._forward_ref_names.get(ref)
        if placeholder is None:
            placeholder = f"_Ref{self._forward_ref_counter}"
            self._forward_ref_counter += 1
            self._forward_ref_names[ref] = placeholder
        return ForwardRef(placeholder)

    def _register_model_for_rebuild(self, model: Type[BaseModel]) -> None:
        """Track a generated model for forward-ref resolution once recursion unwinds."""
        if not model.__pydantic_complete__:
            self._models_to_rebuild.add(model)

    @classmethod
    def _contains_forward_ref(cls, tp: Any, name: str) -> bool:
        """Return True if type annotation tp contains ForwardRef(name)."""
        if isinstance(tp, ForwardRef):
            return tp.__forward_arg__ == name
        for arg in get_args(tp):
            if cls._contains_forward_ref(arg, name):
                return True
        return False

    def _rebuild_pending_models(self) -> None:
        """Rebuild all pending models using generated forward-ref placeholders."""
        if self._building_models or not self._models_to_rebuild:
            return

        namespace: Dict[str, Any] = {}
        for ref, placeholder in self._forward_ref_names.items():
            if ref in self._model_cache:
                namespace[placeholder] = self._model_cache[ref]
            elif ref in self._resolved_ref_types and not self._contains_forward_ref(
                self._resolved_ref_types[ref], placeholder
            ):
                namespace[placeholder] = self._resolved_ref_types[ref]
            else:
                namespace[placeholder] = Any
        for model in self._models_to_rebuild:
            model.model_rebuild(_types_namespace=namespace)
        self._models_to_rebuild.clear()

    @staticmethod
    def _validate_ref_key(ref: Any, mapping_name: str) -> str:
        """Validate local JSON Pointer reference keys used in predefined mappings."""
        if not isinstance(ref, str) or not ref.startswith("#/"):
            raise ValueError(
                f"Invalid {mapping_name} ref '{ref}'. Keys must be local JSON Pointer refs like "
                "'#/definitions/Model'"
            )

        path = ref[2:]
        if not path or any(segment == "" for segment in path.split("/")):
            raise ValueError(
                f"Invalid {mapping_name} ref '{ref}'. Keys must be local JSON Pointer refs "
                "without empty path segments, for example '#/definitions/Model'"
            )
        return ref

    def _validate_predefined_models(
        self,
        predefined_models: Optional[Dict[str, Type[BaseModel]]],
        base_model_type: Type[T],
    ) -> Dict[str, Type[BaseModel]]:
        """Validate and normalize predefined model mappings for $ref resolution."""
        if predefined_models is None:
            return {}
        if not isinstance(predefined_models, dict):
            raise ValueError(
                "predefined_models must be a dict mapping local $ref strings to BaseModel subclasses"
            )

        validated: Dict[str, Type[BaseModel]] = {}
        for ref, model in predefined_models.items():
            ref = self._validate_ref_key(ref, "predefined model")

            if not isinstance(model, type) or not issubclass(model, BaseModel):
                raise ValueError(
                    f"Invalid predefined model for ref '{ref}'. Values must be subclasses of pydantic.BaseModel"
                )
            if not issubclass(model, base_model_type):
                raise ValueError(
                    f"Invalid predefined model for ref '{ref}'. Values must be subclasses of the configured "
                    f"base_model_type ({base_model_type.__name__})"
                )
            validated[ref] = model
        return validated

    def _validate_predefined_refs(
        self,
        predefined_refs: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Validate and normalize predefined non-model reference mappings."""
        if predefined_refs is None:
            return {}
        if not isinstance(predefined_refs, dict):
            raise ValueError(
                "predefined_refs must be a dict mapping local $ref strings to valid type annotations"
            )

        validated: Dict[str, Any] = {}
        for ref, annotation in predefined_refs.items():
            ref = self._validate_ref_key(ref, "predefined ref")
            try:
                TypeAdapter(annotation)
            except Exception as exc:
                raise ValueError(
                    f"Invalid predefined ref type for '{ref}'. Value must be a valid "
                    "Pydantic-compatible type annotation."
                ) from exc
            validated[ref] = annotation
        return validated

    @staticmethod
    def _get_ref_title(ref: str) -> str:
        ref_parts = ref.split("/")
        return ref_parts[-1] if ref_parts else "DynamicModel"

    def _create_predefined_type_root_model(
        self, ref: str, value_type: Any = None
    ) -> Type[T]:
        """Wrap a predefined non-model ref type into a RootModel for top-level $ref schemas."""
        cached_model = self._predefined_ref_root_models.get(ref)
        if cached_model is not None:
            return cached_model
        if value_type is None:
            value_type = self._ref_type_cache[ref]
        title = self._get_ref_title(ref)
        model = type(title, (RootModel[value_type],), {})
        self._predefined_ref_root_models[ref] = model
        return model

    def create_pydantic_model(
        self,
        schema: Dict[str, Any],
        root_schema: Optional[Dict[str, Any]] = None,
        allow_undefined_array_items: bool = False,
        allow_undefined_type: bool = False,
        populate_by_name: bool = False,
        _schema_ref: Optional[str] = None,
    ) -> Type[T]:
        """
        Creates a Pydantic model from a JSON Schema definition.

        Args:
            schema: The JSON Schema to convert
            root_schema: The root schema containing definitions
            allow_undefined_array_items: If True, allows arrays without items schema
            allow_undefined_type: If True, allows schemas without an explicit type
            populate_by_name: If True, allows population of model fields by name and alias
            _schema_ref: Internal parameter to track the original $ref of the schema

        Returns:
            A Pydantic model class
        """
        with self._build_scope():
            return self._create_pydantic_model(
                schema=schema,
                root_schema=root_schema,
                allow_undefined_array_items=allow_undefined_array_items,
                allow_undefined_type=allow_undefined_type,
                populate_by_name=populate_by_name,
                _schema_ref=_schema_ref,
            )

    def _create_pydantic_model(
        self,
        schema: Dict[str, Any],
        root_schema: Optional[Dict[str, Any]] = None,
        allow_undefined_array_items: bool = False,
        allow_undefined_type: bool = False,
        populate_by_name: bool = False,
        _schema_ref: Optional[str] = None,
    ) -> Type[T]:
        with self._enter_schema_node():
            if root_schema is None:
                root_schema = schema

            # Store the original ref if present for tracking
            # Use the passed ref or extract from schema
            original_ref = _schema_ref or schema.get("$ref")
            tracked_refs: List[str] = []

            # Handle references hop-by-hop so predefined mappings/caches apply at every hop
            if "$ref" in schema:
                res = self._resolve_ref_chain(schema["$ref"], root_schema)
                if res.hit:
                    if res.is_predefined_ref:
                        return self._create_predefined_type_root_model(
                            res.terminal_ref, value_type=res.value
                        )
                    return res.value

                tracked_refs = list(
                    dict.fromkeys(
                        ([original_ref] if original_ref else []) + res.ref_chain
                    )
                )
                schema = res.schema  # type: ignore[assignment]

            with self._building_ref_context(tracked_refs):
                # Handle combiners
                if "allOf" in schema:
                    result = self.combiner_handler.handle_all_of(
                        schema["allOf"],
                        root_schema,
                        allow_undefined_array_items,
                        allow_undefined_type,
                        populate_by_name,
                    )
                    if original_ref or tracked_refs:
                        all_refs = list(
                            dict.fromkeys(
                                ([original_ref] if original_ref else []) + tracked_refs
                            )
                        )
                        if isinstance(result, type) and issubclass(result, BaseModel):
                            for r in all_refs:
                                self._model_cache[r] = result
                        for r in all_refs:
                            self._building_models.discard(r)
                    self._rebuild_pending_models()
                    return result
                if "anyOf" in schema:
                    result = self.combiner_handler.handle_any_of(
                        schema["anyOf"],
                        root_schema,
                        allow_undefined_array_items,
                        allow_undefined_type,
                        populate_by_name,
                    )
                    for r in ([original_ref] if original_ref else []) + tracked_refs:
                        self._building_models.discard(r)
                    self._rebuild_pending_models()
                    return result
                if "oneOf" in schema:
                    result = self.combiner_handler.handle_one_of(
                        schema["oneOf"],
                        root_schema,
                        allow_undefined_array_items,
                        allow_undefined_type,
                        populate_by_name,
                    )
                    if original_ref or tracked_refs:
                        all_refs = list(
                            dict.fromkeys(
                                ([original_ref] if original_ref else []) + tracked_refs
                            )
                        )
                        if isinstance(result, type) and issubclass(result, BaseModel):
                            for r in all_refs:
                                self._model_cache[r] = result
                        for r in all_refs:
                            self._building_models.discard(r)
                    self._rebuild_pending_models()
                    return result

                # Handle top-level arrays
                if schema.get("type") == "array":
                    model = self._create_array_root_model(
                        schema, root_schema, allow_undefined_array_items, original_ref
                    )
                    for r in tracked_refs:
                        self._model_cache[r] = model
                        self._building_models.discard(r)
                    self._rebuild_pending_models()
                    return model

                # Handle top-level scalars
                # We check for explicit scalar types or enum/const
                schema_type = schema.get("type")
                is_scalar = (
                    (
                        isinstance(schema_type, str)
                        and schema_type in ("string", "integer", "number", "boolean", "null")
                    )
                    or (
                        isinstance(schema_type, list)
                        and "object" not in schema_type
                        and "array" not in schema_type
                    )
                    or "enum" in schema
                    or "const" in schema
                )

                if is_scalar:
                    model = self._create_scalar_root_model(
                        schema,
                        root_schema,
                        allow_undefined_array_items,
                        allow_undefined_type,
                        original_ref,
                    )
                    for r in tracked_refs:
                        self._model_cache[r] = model
                        self._building_models.discard(r)
                    self._rebuild_pending_models()
                    return model

                # Get model properties
                # If this schema is referenced, use the ref name as the title if no title is provided
                if original_ref and "title" not in schema:
                    ref_parts = original_ref.split("/")
                    title = ref_parts[-1] if ref_parts else "DynamicModel"
                else:
                    title = schema.get("title", "DynamicModel")
                description = schema.get("description")
                properties = schema.get("properties", {})
                required = schema.get("required", [])

                # Extract model-level json_schema_extra
                model_extra = {
                    key: value
                    for key, value in schema.items()
                    if key not in self.STANDARD_MODEL_PROPERTIES
                }

                # Build field definitions
                fields = {}
                for field_name, field_schema in properties.items():
                    field_type = self._get_field_type(
                        field_schema,
                        root_schema,
                        allow_undefined_array_items,
                        allow_undefined_type,
                        populate_by_name,
                        apply_constraints=False,
                    )
                    model_field_name, alias = self._sanitize_field_name(
                        field_name, set(properties)
                    )
                    field_info = self._build_field_info(
                        field_schema, field_name in required, alias=alias
                    )
                    fields[model_field_name] = (field_type, field_info)

                # Create the model with or without json_schema_extra
                if model_extra:
                    # Create a dynamic base class with the config
                    class DynamicBase(self.base_model_type):
                        model_config = ConfigDict(
                            json_schema_extra=model_extra,
                            populate_by_name=populate_by_name,
                        )

                    model = create_model(title, __base__=DynamicBase, **fields)
                else:
                    model = create_model(
                        title,
                        __base__=self.base_model_type,
                        __config__=ConfigDict(populate_by_name=populate_by_name),
                        **fields,
                    )

                if description:
                    model.__doc__ = description

                # Cache the model if it was referenced
                all_refs = list(
                    dict.fromkeys(
                        ([original_ref] if original_ref else []) + tracked_refs
                    )
                )
                if all_refs:
                    for r in all_refs:
                        self._model_cache[r] = model
                        self._building_models.discard(r)
                    # Mark model for rebuild after all models are created
                    self._models_to_rebuild.add(model)
                elif not model.__pydantic_complete__:
                    self._models_to_rebuild.add(model)

                # If this is the top-level call (no models being built), rebuild all models
                self._rebuild_pending_models()

                return model

    def _create_array_root_model(
        self,
        schema: Dict[str, Any],
        root_schema: Dict[str, Any],
        allow_undefined_array_items: bool,
        original_ref: Optional[str],
    ) -> Type[T]:
        """
        Creates a RootModel for top-level array schemas.

        Args:
            schema: The array schema definition
            root_schema: The root schema containing definitions
            allow_undefined_array_items: Whether to allow arrays without items
            original_ref: The original reference if this was a $ref

        Returns:
            A RootModel class that validates arrays
        """
        # Get the title for the model
        if original_ref and "title" not in schema:
            ref_parts = original_ref.split("/")
            title = ref_parts[-1] if ref_parts else "DynamicModel"
        else:
            title = schema.get("title", "DynamicModel")

        # Get description
        description = schema.get("description")

        # Resolve the item type
        items_schema = schema.get("items")
        if not items_schema:
            if allow_undefined_array_items:
                item_type = Any
            else:
                from .exceptions import TypeError

                raise TypeError("Array type must specify 'items' schema")
        else:
            item_type = self._get_field_type(
                items_schema, root_schema, allow_undefined_array_items
            )

        # Determine if we need to use Set or List
        if schema.get("uniqueItems", False):
            array_type = Set[item_type]
        else:
            array_type = List[item_type]

        # Build constraints for the array
        constraints = self.constraint_builder.build_constraints(schema)

        # Extract model-level json_schema_extra (non-standard properties)
        model_extra = {
            key: value
            for key, value in schema.items()
            if key not in self.STANDARD_MODEL_PROPERTIES
        }

        # Create the RootModel class dynamically
        # RootModel requires the type to be specified as a generic parameter
        # We create a class that properly inherits from RootModel[array_type]

        # Build the class namespace
        namespace = {}
        if description:
            namespace["__doc__"] = description

        # Add model_config if we have extra properties
        if model_extra:
            namespace["model_config"] = ConfigDict(json_schema_extra=model_extra)

        # Apply constraints to the root field using Annotated
        if constraints:
            # Use Annotated to add Field constraints to the array type
            root_type = Annotated[array_type, Field(**constraints)]
        else:
            root_type = array_type
        namespace["__annotations__"] = {"root": root_type}

        # Create the RootModel subclass
        model = type(title, (RootModel[array_type],), namespace)

        # Cache the model if it was referenced
        if original_ref:
            self._model_cache[original_ref] = model
            self._building_models.discard(original_ref)
            # Mark model for rebuild if needed
            self._models_to_rebuild.add(model)
        elif not model.__pydantic_complete__:
            self._models_to_rebuild.add(model)

        # Rebuild models if this is the top-level call
        self._rebuild_pending_models()

        return model

    def _create_scalar_root_model(
        self,
        schema: Dict[str, Any],
        root_schema: Dict[str, Any],
        allow_undefined_array_items: bool,
        allow_undefined_type: bool,
        original_ref: Optional[str],
    ) -> Type[T]:
        """
        Creates a RootModel for top-level scalar schemas (string, integer, etc).

        Args:
            schema: The JSON Schema fragment describing the scalar value.
            root_schema: The root JSON Schema document containing shared definitions.
            allow_undefined_array_items: Whether to allow array items without an explicit type
                when resolving nested schemas.
            allow_undefined_type: Whether to allow schemas that do not declare an explicit
                ``type`` field when resolving the scalar type.
            original_ref: The original JSON Schema ``$ref`` string for this schema, if any.

        Returns:
            Type[T]: A Pydantic ``RootModel`` subclass that represents the scalar schema.
        """
        # Get the title for the model
        if original_ref and "title" not in schema:
            ref_parts = original_ref.split("/")
            title = ref_parts[-1] if ref_parts else "DynamicModel"
        else:
            title = schema.get("title", "DynamicModel")

        description = schema.get("description")

        # Resolve the scalar type and apply constraints (including format validators)
        root_type = self._resolve_field_schema_type(
            schema,
            root_schema,
            allow_undefined_array_items,
            allow_undefined_type,
            populate_by_name=False,
            apply_constraints=True,
        )

        # Extract model-level json_schema_extra
        model_extra = {
            key: value
            for key, value in schema.items()
            if key not in self.STANDARD_MODEL_PROPERTIES
        }

        # Build the class namespace
        namespace = {}
        if description:
            namespace["__doc__"] = description

        if model_extra:
            namespace["model_config"] = ConfigDict(json_schema_extra=model_extra)

        namespace["__annotations__"] = {"root": root_type}

        model = type(title, (RootModel[root_type],), namespace)

        if original_ref:
            self._model_cache[original_ref] = model
            self._building_models.discard(original_ref)
            self._models_to_rebuild.add(model)
        elif not model.__pydantic_complete__:
            self._models_to_rebuild.add(model)

        self._rebuild_pending_models()

        return model

    def _get_field_type(
        self,
        field_schema: Dict[str, Any],
        root_schema: Dict[str, Any],
        allow_undefined_array_items: bool = False,
        allow_undefined_type: bool = False,
        populate_by_name: bool = False,
        apply_constraints: bool = True,
    ) -> Any:
        """Resolves the Python type for a field schema."""
        with self._enter_schema_node():
            # Store the original ref if present
            original_ref = field_schema.get("$ref")

            if "$ref" in field_schema:
                res = self._resolve_ref_chain(field_schema["$ref"], root_schema)
                if res.hit:
                    return res.value

                tracked_refs = res.ref_chain
                with self._building_ref_context(tracked_refs):
                    field_type = self._resolve_field_schema_type(
                        res.schema,  # type: ignore[arg-type]
                        root_schema,
                        allow_undefined_array_items,
                        allow_undefined_type,
                        populate_by_name,
                        original_ref,
                        apply_constraints=True,
                    )

                # Cache non-model types too (combiners, arrays, enums, primitives),
                # otherwise later refs to the same definition resolve to a forward ref
                for r in tracked_refs:
                    if isinstance(field_type, type) and issubclass(field_type, BaseModel):
                        self._model_cache[r] = field_type
                    self._resolved_ref_types[r] = field_type
                self._rebuild_pending_models()
                return field_type

            return self._resolve_field_schema_type(
                field_schema,
                root_schema,
                allow_undefined_array_items,
                allow_undefined_type,
                populate_by_name,
                apply_constraints=apply_constraints,
            )

    def _resolve_field_schema_type(
        self,
        field_schema: Dict[str, Any],
        root_schema: Dict[str, Any],
        allow_undefined_array_items: bool,
        allow_undefined_type: bool,
        populate_by_name: bool,
        original_ref: Optional[str] = None,
        apply_constraints: bool = True,
    ) -> Any:
        """Resolves the Python type for an already dereferenced field schema."""
        # Handle combiners
        if "allOf" in field_schema:
            return self.combiner_handler.handle_all_of(
                field_schema["allOf"],
                root_schema,
                allow_undefined_array_items,
                allow_undefined_type,
                populate_by_name,
            )
        if "anyOf" in field_schema:
            return self.combiner_handler.handle_any_of(
                field_schema["anyOf"],
                root_schema,
                allow_undefined_array_items,
                allow_undefined_type,
                populate_by_name,
            )
        if "oneOf" in field_schema:
            return self.combiner_handler.handle_one_of(
                field_schema["oneOf"],
                root_schema,
                allow_undefined_array_items,
                allow_undefined_type,
                populate_by_name,
            )

        # Check const/enum before decomposing list types so nullable list types
        # do not accept None unless const is None or None is in enum.
        if "const" in field_schema or "enum" in field_schema:
            return self.type_resolver.resolve_type(
                schema=field_schema,
                root_schema=root_schema,
                allow_undefined_array_items=allow_undefined_array_items,
                allow_undefined_type=allow_undefined_type,
            )

        # Handle list-typed unions (e.g. ["array", "null"], ["object", "null"])
        # through _get_field_type so caching, cycle detection, predefined models/refs,
        # and depth/node limits apply instead of bypassing into TypeResolver.
        schema_type = field_schema.get("type")
        if isinstance(schema_type, list):
            deduped_types = []
            for t in schema_type:
                if t not in deduped_types:
                    deduped_types.append(t)
            schema_type = deduped_types
            if "null" in schema_type:
                other_types = [t for t in schema_type if t != "null"]
                if len(other_types) == 0:
                    return type(None)
                resolved_types = []
                for t in other_types:
                    branch_schema = {**field_schema, "type": t}
                    if (
                        t == "object"
                        and original_ref
                        and "title" not in branch_schema
                    ):
                        branch_schema["title"] = self._get_ref_title(original_ref)
                    resolved_types.append(
                        self._get_field_type(
                            branch_schema,
                            root_schema,
                            allow_undefined_array_items,
                            allow_undefined_type,
                            populate_by_name,
                            apply_constraints=apply_constraints,
                        )
                    )
                if len(resolved_types) == 1:
                    return Optional[resolved_types[0]]
                return Optional[Union[tuple(resolved_types)]]
            else:
                if len(schema_type) == 0:
                    from .exceptions import TypeError as JsonSchemaTypeError

                    raise JsonSchemaTypeError("Type list cannot be empty")
                if len(schema_type) == 1:
                    branch_schema = {**field_schema, "type": schema_type[0]}
                    if (
                        schema_type[0] == "object"
                        and original_ref
                        and "title" not in branch_schema
                    ):
                        branch_schema["title"] = self._get_ref_title(original_ref)
                    return self._get_field_type(
                        branch_schema,
                        root_schema,
                        allow_undefined_array_items,
                        allow_undefined_type,
                        populate_by_name,
                        apply_constraints=apply_constraints,
                    )
                resolved_types = []
                for t in schema_type:
                    branch_schema = {**field_schema, "type": t}
                    if (
                        t == "object"
                        and original_ref
                        and "title" not in branch_schema
                    ):
                        branch_schema["title"] = self._get_ref_title(original_ref)
                    resolved_types.append(
                        self._get_field_type(
                            branch_schema,
                            root_schema,
                            allow_undefined_array_items,
                            allow_undefined_type,
                            populate_by_name,
                            apply_constraints=apply_constraints,
                        )
                    )
                return Union[tuple(resolved_types)]

        # Infer object/array type when omitted so inferred schemas do not bypass
        # caching, cycle detection, predefined models/refs, and depth/node limits.
        if (
            schema_type is None
            and "enum" not in field_schema
            and "const" not in field_schema
        ):
            if "properties" in field_schema:
                schema_type = "object"
            elif "items" in field_schema:
                schema_type = "array"

        # Handle arrays by recursively processing items
        if schema_type == "array":
            items_schema = field_schema.get("items")
            if not items_schema:
                if allow_undefined_array_items:
                    array_type: Any = List[Any]
                else:
                    from .exceptions import TypeError

                    raise TypeError("Array type must specify 'items' schema")
            else:
                # Recursively process the items schema through the model builder
                # This ensures that object types get proper models created and
                # item-level constraints are enforced.
                item_type = self._get_field_type(
                    items_schema,
                    root_schema,
                    allow_undefined_array_items,
                    allow_undefined_type,
                    populate_by_name,
                    apply_constraints=True,
                )

                if field_schema.get("uniqueItems", False):
                    array_type = Set[item_type]
                else:
                    array_type = List[item_type]

            return self.constraint_builder.apply_constraints(
                array_type,
                field_schema,
                include_field_constraints=apply_constraints,
            )

        # Handle nested objects by recursively creating models
        if schema_type == "object" and "properties" in field_schema:
            # Build the model and cache/cleanup if we tracked this ref
            # Pass the original ref so the model can be named correctly
            model = self.create_pydantic_model(
                field_schema,
                root_schema,
                allow_undefined_array_items,
                allow_undefined_type,
                populate_by_name,
                _schema_ref=original_ref,
            )

            # If we were tracking a ref for this field, cache and cleanup
            if original_ref and original_ref in self._building_models:
                self._model_cache[original_ref] = model
                self._building_models.discard(original_ref)
                # Mark model for rebuild after all models are created
                self._models_to_rebuild.add(model)

            return model

        resolved_type = self.type_resolver.resolve_type(
            schema=field_schema,
            root_schema=root_schema,
            allow_undefined_array_items=allow_undefined_array_items,
            allow_undefined_type=allow_undefined_type,
        )
        return self.constraint_builder.apply_constraints(
            resolved_type,
            field_schema,
            include_field_constraints=apply_constraints,
        )

    def _build_field_info(
        self,
        field_schema: Dict[str, Any],
        required: bool,
        alias: Optional[str] = None,
    ) -> Field:
        """Creates a Pydantic Field with constraints from schema.
        If the field_name is invalid as a model field name, it adds the original name as an alias.
        """
        field_kwargs = {}

        # Add constraints
        constraints = self.constraint_builder.build_constraints(field_schema)
        if isinstance(constraints, type):
            pass  # Type will be handled by type_resolver
        elif isinstance(constraints, dict):
            field_kwargs.update(constraints)

        # Handle description
        if "description" in field_schema:
            field_kwargs["description"] = field_schema["description"]

        # Handle default value
        if "default" in field_schema:
            field_kwargs["default"] = field_schema["default"]
            if field_schema["default"] is not None:
                field_kwargs["validate_default"] = True
        elif not required:
            field_kwargs["default"] = None

        # Handle alias
        if alias:
            field_kwargs["alias"] = alias

        # Extract field-level json_schema_extra
        field_extra = {
            key: value
            for key, value in field_schema.items()
            if key not in self.STANDARD_FIELD_PROPERTIES
        }

        if field_extra:
            field_kwargs["json_schema_extra"] = field_extra

        return Field(**field_kwargs)

    @staticmethod
    def _sanitize_field_name(field_name: str, invalid_names: set) -> tuple[str, Optional[str]]:
        """Sanitizes field names to be valid Pydantic field names.
        Returns the sanitized field name and an optional alias if the name was changed.
        """
        # If the sanitized name is different, return the alias
        sanitized_name = field_name
        alias = None
        if field_name.startswith("_"):
            sanitized_name, alias = field_name[1:], field_name
            if sanitized_name in invalid_names:
                raise SchemaError(
                    f"Duplicate field name after sanitization: '{sanitized_name}'\nPydantic does "
                    "not support field names starting with underscores when another field would "
                    "result in the same name."
                )
        return sanitized_name, alias
