from datetime import date, datetime, time
import re
from typing import Annotated, Any, Dict, Literal, Optional
from uuid import UUID

from pydantic import AfterValidator, AnyUrl, Field, ValidatorFunctionWrapHandler, WrapValidator

from .exceptions import SchemaError
from .interfaces import IConstraintBuilder

EMAIL_PATTERN = r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$"

FORMAT_TYPES = {
    "date-time": datetime,
    "date": date,
    "time": time,
    "uri": AnyUrl,
    "uuid": UUID,
}


def _make_pattern_validator(pattern: str) -> AfterValidator:
    """Create an AfterValidator enforcing an additional regex pattern on strings."""
    try:
        compiled = re.compile(pattern)
    except re.error as exc:
        raise SchemaError(f"Invalid regex pattern '{pattern}': {exc}") from exc

    def _validate(value: Any) -> Any:
        if isinstance(value, str) and compiled.search(value) is None:
            raise ValueError(f"String should match pattern '{pattern}'")
        return value

    return AfterValidator(_validate)


def _make_string_format_validator(
    min_length: Optional[int] = None,
    max_length: Optional[int] = None,
    pattern: Optional[str] = None,
) -> WrapValidator:
    """Create a WrapValidator enforcing string constraints alongside non-str format types."""
    if pattern is not None:
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            raise SchemaError(f"Invalid regex pattern '{pattern}': {exc}") from exc
    else:
        compiled = None

    def _validate(value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        validated = handler(value)
        if validated is None:
            return None
        if isinstance(value, str):
            raw = value
        elif isinstance(validated, (datetime, date, time)):
            raw = validated.isoformat()
        else:
            raw = str(validated)
        if min_length is not None and len(raw) < min_length:
            raise ValueError(
                f"String should have at least {min_length} characters"
            )
        if max_length is not None and len(raw) > max_length:
            raise ValueError(
                f"String should have at most {max_length} characters"
            )
        if compiled is not None and compiled.search(raw) is None:
            raise ValueError(f"String should match pattern '{pattern}'")
        return validated

    return WrapValidator(_validate)


class ConstraintBuilder(IConstraintBuilder):
    """Builds Pydantic field constraints from JSON Schema"""

    def build_constraints(self, schema: Dict[str, Any]) -> Dict[str, Any]:
        """Extract field constraints from schema."""
        constraints = {}

        # String constraints
        if "minLength" in schema:
            constraints["min_length"] = schema["minLength"]
        if "maxLength" in schema:
            constraints["max_length"] = schema["maxLength"]
        if "pattern" in schema:
            constraints["pattern"] = schema["pattern"]
        # Handle const values first
        if "const" in schema:
            return Literal[schema["const"]]

        if "format" in schema:
            format_type = schema["format"]
            if format_type == "email":
                constraints["pattern"] = EMAIL_PATTERN
                return constraints
            elif format_type == "date-time":
                return datetime
            elif format_type == "date":
                return date
            elif format_type == "time":
                return time
            elif format_type == "uri":
                return AnyUrl
            elif format_type == "uuid":
                return UUID

        # Number constraints
        if "minimum" in schema:
            constraints["ge"] = schema["minimum"]
        if "maximum" in schema:
            constraints["le"] = schema["maximum"]
        if "exclusiveMinimum" in schema:
            constraints["gt"] = schema["exclusiveMinimum"]
        if "exclusiveMaximum" in schema:
            constraints["lt"] = schema["exclusiveMaximum"]
        if "multipleOf" in schema:
            constraints["multiple_of"] = schema["multipleOf"]

        # Array constraints
        if "minItems" in schema:
            constraints["min_length"] = schema["minItems"]
        if "maxItems" in schema:
            constraints["max_length"] = schema["maxItems"]

        return constraints

    def apply_constraints(
        self,
        base_type: Any,
        schema: Dict[str, Any],
        include_field_constraints: bool = True,
    ) -> Any:
        """Wrap a resolved Python type with Annotated constraints from schema.

        When ``include_field_constraints`` is False, standard Field constraints that
        are already applied by ``_build_field_info`` on the outer field are skipped,
        while format-specific string validators (such as ``pattern``/``minLength``/
        ``maxLength`` alongside ``format: "uri"`` or an explicit ``pattern`` alongside
        ``format: "email"``) are still attached so they are never silently dropped.
        """
        if "const" in schema or "enum" in schema:
            return base_type

        schema_type = schema.get("type")
        if isinstance(schema_type, list):
            return base_type

        if schema_type is None:
            if "properties" in schema:
                schema_type = "object"
            elif "items" in schema:
                schema_type = "array"

        if schema_type in ("object", "boolean", "null"):
            return base_type

        metadata = []
        format_type = schema.get("format") if schema_type in ("string", None) else None

        if format_type in FORMAT_TYPES:
            min_length = schema.get("minLength")
            max_length = schema.get("maxLength")
            pattern = schema.get("pattern")
            if (
                min_length is not None
                or max_length is not None
                or pattern is not None
            ):
                metadata.append(
                    _make_string_format_validator(
                        min_length=min_length,
                        max_length=max_length,
                        pattern=pattern,
                    )
                )
        elif format_type == "email":
            if include_field_constraints:
                field_kwargs: Dict[str, Any] = {"pattern": EMAIL_PATTERN}
                if "minLength" in schema:
                    field_kwargs["min_length"] = schema["minLength"]
                if "maxLength" in schema:
                    field_kwargs["max_length"] = schema["maxLength"]
                metadata.append(Field(**field_kwargs))
            if "pattern" in schema:
                metadata.append(_make_pattern_validator(schema["pattern"]))
        elif include_field_constraints:
            field_kwargs = {}
            if schema_type in ("string", None):
                if "minLength" in schema:
                    field_kwargs["min_length"] = schema["minLength"]
                if "maxLength" in schema:
                    field_kwargs["max_length"] = schema["maxLength"]
                if "pattern" in schema:
                    field_kwargs["pattern"] = schema["pattern"]
            if schema_type in ("integer", "number", None):
                if "minimum" in schema:
                    field_kwargs["ge"] = schema["minimum"]
                if "maximum" in schema:
                    field_kwargs["le"] = schema["maximum"]
                if "exclusiveMinimum" in schema:
                    field_kwargs["gt"] = schema["exclusiveMinimum"]
                if "exclusiveMaximum" in schema:
                    field_kwargs["lt"] = schema["exclusiveMaximum"]
                if "multipleOf" in schema:
                    field_kwargs["multiple_of"] = schema["multipleOf"]
            if schema_type in ("array", None):
                if "minItems" in schema:
                    field_kwargs["min_length"] = schema["minItems"]
                if "maxItems" in schema:
                    field_kwargs["max_length"] = schema["maxItems"]
            if field_kwargs:
                metadata.append(Field(**field_kwargs))

        if metadata:
            return Annotated[(base_type, *metadata)]
        return base_type

    def merge_constraints(
        self, schema1: Dict[str, Any], schema2: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Merges constraints from two schemas for the same property."""
        merged = schema1.copy()

        # Handle numeric constraints
        for constraint in [
            "minimum",
            "maximum",
            "exclusiveMinimum",
            "exclusiveMaximum",
            "multipleOf",
        ]:
            if constraint in schema2:
                if constraint in merged:
                    if "minimum" in constraint or "exclusiveMinimum" in constraint:
                        merged[constraint] = max(
                            merged[constraint], schema2[constraint]
                        )
                    else:
                        merged[constraint] = min(
                            merged[constraint], schema2[constraint]
                        )
                else:
                    merged[constraint] = schema2[constraint]

        # Handle string constraints
        for constraint in ["minLength", "maxLength", "pattern"]:
            if constraint in schema2:
                if constraint in merged:
                    if "min" in constraint.lower():
                        merged[constraint] = max(
                            merged[constraint], schema2[constraint]
                        )
                    elif "max" in constraint.lower():
                        merged[constraint] = min(
                            merged[constraint], schema2[constraint]
                        )
                    else:
                        # For pattern, combine with AND logic
                        merged[constraint] = (
                            f"(?={merged[constraint]})(?={schema2[constraint]})"
                        )
                else:
                    merged[constraint] = schema2[constraint]

        return merged
