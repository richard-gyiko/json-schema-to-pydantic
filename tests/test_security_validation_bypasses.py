"""Regression tests for validation bypasses across $ref, items, anyOf/oneOf, format, and nested objects."""

from datetime import date, datetime, time

import pytest
from pydantic import BaseModel, ValidationError

from json_schema_to_pydantic import SchemaError, create_model


class TestRefConstraints:
    """Constraints defined inside $ref target schemas must be enforced."""

    def test_ref_string_pattern_and_length(self):
        schema = {
            "type": "object",
            "properties": {
                "username": {"$ref": "#/$defs/Username"},
            },
            "required": ["username"],
            "$defs": {
                "Username": {
                    "type": "string",
                    "minLength": 3,
                    "maxLength": 10,
                    "pattern": r"^[a-z0-9_]+$",
                }
            },
        }
        model = create_model(schema)

        assert model(username="alice_1").username == "alice_1"

        with pytest.raises(ValidationError):
            model(username="ab")  # too short
        with pytest.raises(ValidationError):
            model(username="a" * 11)  # too long
        with pytest.raises(ValidationError):
            model(username="Alice!")  # fails pattern

    def test_ref_numeric_constraints(self):
        schema = {
            "type": "object",
            "properties": {
                "port": {"$ref": "#/$defs/Port"},
                "ratio": {"$ref": "#/$defs/Ratio"},
            },
            "required": ["port", "ratio"],
            "$defs": {
                "Port": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 65535,
                    "multipleOf": 1,
                },
                "Ratio": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "exclusiveMaximum": 1,
                },
            },
        }
        model = create_model(schema)

        instance = model(port=443, ratio=0.5)
        assert instance.port == 443
        assert instance.ratio == 0.5

        with pytest.raises(ValidationError):
            model(port=0, ratio=0.5)
        with pytest.raises(ValidationError):
            model(port=70000, ratio=0.5)
        with pytest.raises(ValidationError):
            model(port=443, ratio=0.0)
        with pytest.raises(ValidationError):
            model(port=443, ratio=1.0)

    def test_ref_array_min_max_items(self):
        schema = {
            "type": "object",
            "properties": {
                "tags": {"$ref": "#/$defs/TagList"},
            },
            "required": ["tags"],
            "$defs": {
                "TagList": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 3,
                    "items": {"type": "string", "minLength": 2},
                }
            },
        }
        model = create_model(schema)

        assert model(tags=["sec", "ops"]).tags == ["sec", "ops"]

        with pytest.raises(ValidationError):
            model(tags=[])  # violates minItems
        with pytest.raises(ValidationError):
            model(tags=["aa", "bb", "cc", "dd"])  # violates maxItems
        with pytest.raises(ValidationError):
            model(tags=["a"])  # violates item minLength

    def test_ref_email_format(self):
        schema = {
            "type": "object",
            "properties": {
                "contact": {"$ref": "#/$defs/Email"},
            },
            "required": ["contact"],
            "$defs": {
                "Email": {
                    "type": "string",
                    "format": "email",
                }
            },
        }
        model = create_model(schema)

        assert model(contact="user@example.com").contact == "user@example.com"
        with pytest.raises(ValidationError):
            model(contact="not-an-email")


class TestArrayItemsConstraints:
    """Constraints defined inside array items schemas must be enforced."""

    def test_array_items_string_constraints(self):
        schema = {
            "type": "object",
            "properties": {
                "codes": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "minLength": 3,
                        "maxLength": 6,
                        "pattern": r"^[A-Z]+$",
                    },
                }
            },
            "required": ["codes"],
        }
        model = create_model(schema)

        assert model(codes=["ABC", "XYZ"]).codes == ["ABC", "XYZ"]

        with pytest.raises(ValidationError):
            model(codes=["AB"])  # too short
        with pytest.raises(ValidationError):
            model(codes=["ABCDEFG"])  # too long
        with pytest.raises(ValidationError):
            model(codes=["abc"])  # fails pattern

    def test_array_items_numeric_constraints(self):
        schema = {
            "type": "object",
            "properties": {
                "scores": {
                    "type": "array",
                    "items": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 100,
                    },
                }
            },
            "required": ["scores"],
        }
        model = create_model(schema)

        assert model(scores=[0, 50, 100]).scores == [0, 50, 100]

        with pytest.raises(ValidationError):
            model(scores=[-1])
        with pytest.raises(ValidationError):
            model(scores=[101])

    def test_top_level_array_items_constraints(self):
        schema = {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "string",
                "minLength": 3,
                "pattern": r"^[a-z]+$",
            },
        }
        model = create_model(schema)

        assert model(["abc", "def"]).root == ["abc", "def"]

        with pytest.raises(ValidationError):
            model(["ab"])
        with pytest.raises(ValidationError):
            model(["ABC"])


class TestCombinerBranchConstraints:
    """Constraints inside anyOf and oneOf union branches must be enforced."""

    def test_any_of_nullable_string_constraints(self):
        schema = {
            "type": "object",
            "properties": {
                "slug": {
                    "anyOf": [
                        {
                            "type": "string",
                            "minLength": 3,
                            "pattern": r"^[a-z]+$",
                        },
                        {"type": "null"},
                    ]
                }
            },
            "required": ["slug"],
        }
        model = create_model(schema)

        assert model(slug=None).slug is None
        assert model(slug="valid").slug == "valid"

        with pytest.raises(ValidationError):
            model(slug="ab")  # too short
        with pytest.raises(ValidationError):
            model(slug="INVALID123")  # fails pattern

    def test_one_of_nullable_string_and_number_constraints(self):
        schema = {
            "type": "object",
            "properties": {
                "token": {
                    "oneOf": [
                        {
                            "type": "string",
                            "minLength": 4,
                            "pattern": r"^[a-f0-9]+$",
                        },
                        {"type": "null"},
                    ]
                },
                "limit": {
                    "oneOf": [
                        {"type": "integer", "minimum": 1, "maximum": 10},
                        {"type": "null"},
                    ]
                },
            },
            "required": ["token", "limit"],
        }
        model = create_model(schema)

        instance = model(token="deadbeef", limit=5)
        assert instance.token == "deadbeef"
        assert instance.limit == 5
        assert model(token=None, limit=None).token is None

        with pytest.raises(ValidationError):
            model(token="abc", limit=5)  # too short
        with pytest.raises(ValidationError):
            model(token="zzzz", limit=5)  # fails hex pattern
        with pytest.raises(ValidationError):
            model(token="deadbeef", limit=0)  # below minimum
        with pytest.raises(ValidationError):
            model(token="deadbeef", limit=11)  # above maximum


class TestFormatWithExplicitStringConstraints:
    """format must not discard or overwrite explicit pattern/minLength/maxLength."""

    def test_uri_format_preserves_pattern_and_length(self):
        schema = {
            "type": "object",
            "properties": {
                "webhook": {
                    "type": "string",
                    "format": "uri",
                    "pattern": r"^https://",
                    "maxLength": 40,
                }
            },
            "required": ["webhook"],
        }
        model = create_model(schema)

        instance = model(webhook="https://example.com/hook")
        assert str(instance.webhook) == "https://example.com/hook"

        with pytest.raises(ValidationError):
            model(webhook="javascript:alert(1)")
        with pytest.raises(ValidationError):
            model(webhook="http://example.com/hook")
        with pytest.raises(ValidationError):
            model(webhook="file:///etc/passwd")
        with pytest.raises(ValidationError):
            model(webhook="https://example.com/" + "a" * 30)  # exceeds maxLength

    def test_email_format_preserves_explicit_pattern(self):
        schema = {
            "type": "object",
            "properties": {
                "corp_email": {
                    "type": "string",
                    "format": "email",
                    "pattern": r"@example\.com$",
                    "minLength": 14,
                }
            },
            "required": ["corp_email"],
        }
        model = create_model(schema)

        assert model(corp_email="alice@example.com").corp_email == "alice@example.com"

        with pytest.raises(ValidationError):
            model(corp_email="user@evil.com")  # fails explicit pattern
        with pytest.raises(ValidationError):
            model(corp_email="not an email@example.com")  # fails EMAIL_PATTERN
        with pytest.raises(ValidationError):
            model(corp_email="a@example.com")  # fails minLength (13 < 14)

    def test_uuid_and_datetime_format_preserve_pattern(self):
        schema = {
            "type": "object",
            "properties": {
                "id": {
                    "type": "string",
                    "format": "uuid",
                    "pattern": r"^12345678-",
                },
                "created_at": {
                    "type": "string",
                    "format": "date-time",
                    "pattern": r"Z$",
                },
            },
            "required": ["id", "created_at"],
        }
        model = create_model(schema)

        instance = model(
            id="12345678-1234-5678-1234-567812345678",
            created_at="2026-01-01T00:00:00Z",
        )
        assert str(instance.id) == "12345678-1234-5678-1234-567812345678"

        with pytest.raises(ValidationError):
            model(
                id="87654321-1234-5678-1234-567812345678",
                created_at="2026-01-01T00:00:00Z",
            )
        with pytest.raises(ValidationError):
            model(
                id="12345678-1234-5678-1234-567812345678",
                created_at="2026-01-01T00:00:00+02:00",
            )

    def test_format_with_pattern_inside_ref_and_any_of(self):
        schema = {
            "type": "object",
            "properties": {
                "url": {"$ref": "#/$defs/HttpsUrl"},
                "opt_email": {
                    "anyOf": [
                        {
                            "type": "string",
                            "format": "email",
                            "pattern": r"@example\.com$",
                        },
                        {"type": "null"},
                    ]
                },
            },
            "required": ["url", "opt_email"],
            "$defs": {
                "HttpsUrl": {
                    "type": "string",
                    "format": "uri",
                    "pattern": r"^https://",
                }
            },
        }
        model = create_model(schema)

        instance = model(url="https://example.com", opt_email="bob@example.com")
        assert str(instance.url) == "https://example.com/"
        assert instance.opt_email == "bob@example.com"
        assert model(url="https://example.com", opt_email=None).opt_email is None

        with pytest.raises(ValidationError):
            model(url="http://example.com", opt_email=None)
        with pytest.raises(ValidationError):
            model(url="https://example.com", opt_email="bob@evil.com")

    def test_top_level_scalar_root_model_with_format_and_pattern(self):
        schema = {
            "type": "string",
            "format": "uri",
            "pattern": r"^https://",
            "maxLength": 40,
        }
        model = create_model(schema)

        instance = model("https://example.com/ok")
        assert str(instance.root) == "https://example.com/ok"

        with pytest.raises(ValidationError):
            model("http://example.com/nope")
        with pytest.raises(ValidationError):
            model("https://example.com/" + "a" * 30)

    def test_date_time_and_datetime_instance_with_string_constraints(self):
        schema = {
            "type": "object",
            "properties": {
                "event_date": {
                    "type": "string",
                    "format": "date",
                    "pattern": r"^2026-",
                    "minLength": 10,
                    "maxLength": 10,
                },
                "event_time": {
                    "type": "string",
                    "format": "time",
                    "pattern": r"^09:",
                    "minLength": 8,
                    "maxLength": 8,
                },
                "timestamp": {
                    "type": "string",
                    "format": "date-time",
                    "pattern": r"T",
                },
            },
            "required": ["event_date", "event_time", "timestamp"],
        }
        model = create_model(schema)

        instance = model(
            event_date="2026-05-01",
            event_time="09:30:00",
            timestamp=datetime(2026, 5, 1, 9, 30, 0),
        )
        assert instance.event_date == date(2026, 5, 1)
        assert instance.event_time == time(9, 30, 0)
        assert instance.timestamp == datetime(2026, 5, 1, 9, 30, 0)

        with pytest.raises(ValidationError):
            model(
                event_date="2025-05-01",
                event_time="09:30:00",
                timestamp=datetime(2026, 5, 1, 9, 30, 0),
            )
        with pytest.raises(ValidationError):
            model(
                event_date="2026-05-01",
                event_time="10:30:00",
                timestamp=datetime(2026, 5, 1, 9, 30, 0),
            )
        with pytest.raises(ValidationError):
            model(
                event_date="2026-05-01",
                event_time="09:30",  # fails minLength (5 < 8)
                timestamp=datetime(2026, 5, 1, 9, 30, 0),
            )

    def test_invalid_regex_pattern_raises_schema_error(self):
        with pytest.raises(SchemaError):
            create_model(
                {
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": "string",
                            "format": "uri",
                            "pattern": "[unterminated",
                        }
                    },
                }
            )

        with pytest.raises(SchemaError):
            create_model(
                {
                    "type": "object",
                    "properties": {
                        "email": {
                            "type": "string",
                            "format": "email",
                            "pattern": "[unterminated",
                        }
                    },
                }
            )


class TestNestedAndNullableObjectSchemas:
    """Nested objects omitting type or using list types must validate properties and required keys."""

    def test_nested_object_omitting_type_validates_fields(self):
        schema = {
            "type": "object",
            "properties": {
                "config": {
                    "properties": {
                        "host": {"type": "string", "minLength": 1},
                        "port": {"type": "integer", "minimum": 1, "maximum": 65535},
                    },
                    "required": ["host", "port"],
                }
            },
            "required": ["config"],
        }
        model = create_model(schema)

        instance = model(config={"host": "localhost", "port": 8080})
        assert isinstance(instance.config, BaseModel)
        assert instance.config.host == "localhost"
        assert instance.config.port == 8080

        # Missing required key must fail (not be accepted as bare dict)
        with pytest.raises(ValidationError):
            model(config={"host": "localhost"})
        # Invalid field type/constraint must fail
        with pytest.raises(ValidationError):
            model(config={"host": "localhost", "port": "not-a-port"})
        with pytest.raises(ValidationError):
            model(config={"host": "", "port": 8080})

    def test_nullable_list_typed_object_validates_fields(self):
        schema = {
            "type": "object",
            "properties": {
                "auth": {
                    "type": ["object", "null"],
                    "properties": {
                        "token": {"type": "string", "minLength": 8},
                    },
                    "required": ["token"],
                }
            },
            "required": ["auth"],
        }
        model = create_model(schema)

        assert model(auth=None).auth is None
        instance = model(auth={"token": "secret123"})
        assert isinstance(instance.auth, BaseModel)
        assert instance.auth.token == "secret123"

        # Missing required field must fail
        with pytest.raises(ValidationError):
            model(auth={})
        # Constraint violation must fail
        with pytest.raises(ValidationError):
            model(auth={"token": "short"})

    def test_nullable_object_ref_validates_fields(self):
        schema = {
            "type": "object",
            "properties": {
                "primary": {"$ref": "#/$defs/Endpoint"},
                "fallback": {"$ref": "#/$defs/Endpoint"},
            },
            "required": ["primary", "fallback"],
            "$defs": {
                "Endpoint": {
                    "type": ["object", "null"],
                    "properties": {
                        "url": {
                            "type": "string",
                            "format": "uri",
                            "pattern": r"^https://",
                        }
                    },
                    "required": ["url"],
                }
            },
        }
        model = create_model(schema)

        instance = model(primary={"url": "https://a.example.com"}, fallback=None)
        assert isinstance(instance.primary, BaseModel)
        assert instance.fallback is None

        with pytest.raises(ValidationError):
            model(primary={"url": "http://insecure.example.com"}, fallback=None)
        with pytest.raises(ValidationError):
            model(primary={}, fallback=None)

    def test_const_and_enum_with_nullable_list_type(self):
        schema = {
            "type": "object",
            "properties": {
                "fixed": {"type": ["string", "null"], "const": "abc"},
                "null_const": {"type": ["string", "null"], "const": None},
                "choice": {"type": ["string", "null"], "enum": ["a", "b"]},
                "nullable_choice": {
                    "type": ["string", "null"],
                    "enum": ["a", None],
                },
            },
            "required": ["fixed", "null_const", "choice", "nullable_choice"],
        }
        model = create_model(schema)

        instance = model(
            fixed="abc",
            null_const=None,
            choice="a",
            nullable_choice=None,
        )
        assert instance.fixed == "abc"
        assert instance.null_const is None
        assert instance.choice == "a"
        assert instance.nullable_choice is None

        # None must be rejected when not permitted by const/enum
        with pytest.raises(ValidationError):
            model(
                fixed=None,
                null_const=None,
                choice="a",
                nullable_choice=None,
            )
        with pytest.raises(ValidationError):
            model(
                fixed="abc",
                null_const=None,
                choice=None,
                nullable_choice=None,
            )
        with pytest.raises(ValidationError):
            model(
                fixed="abc",
                null_const="not-none",
                choice="a",
                nullable_choice=None,
            )

    def test_recursive_nullable_object_ref_validates_nested_nodes(self):
        schema = {
            "type": "object",
            "properties": {
                "head": {"$ref": "#/$defs/Node"},
            },
            "required": ["head"],
            "$defs": {
                "Node": {
                    "type": ["object", "null"],
                    "properties": {
                        "value": {"type": "integer", "minimum": 1},
                        "next": {"$ref": "#/$defs/Node"},
                    },
                    "required": ["value"],
                }
            },
        }
        model = create_model(schema)
        assert model.__pydantic_complete__

        assert model(head=None).head is None
        instance = model(head={"value": 1, "next": {"value": 2, "next": None}})
        assert isinstance(instance.head, BaseModel)
        assert instance.head.value == 1
        assert isinstance(instance.head.next, BaseModel)
        assert instance.head.next.value == 2
        assert instance.head.next.next is None

        # Recursive `next` must validate as Node (not accept arbitrary dicts)
        with pytest.raises(ValidationError):
            model(head={"value": 1, "next": {"unexpected": "dict"}})
        with pytest.raises(ValidationError):
            model(head={"value": 1, "next": {"value": 0}})
