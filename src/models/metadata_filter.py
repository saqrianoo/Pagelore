"""User metadata on documents: validating what is stored, and turning a
filter expression into SQL over ``documents.user_metadata`` (JSONB, GIN
indexed).

Metadata is flat: ``{key: value}`` where a value is a string, number,
boolean, null or a list of those.

A filter is a dict of conditions, all of which must hold::

    {"team": "legal",                        # equal (or a list containing it)
     "year": {"$gte": 2023, "$lt": 2026},    # numbers, or strings (ISO dates)
     "tags": {"$in": ["policy", "hr"]},      # any of
     "draft": {"$exists": false},
     "$or": [{"region": "eu"}, {"region": "us"}],
     "$not": {"status": "archived"}}

Operators: $eq, $ne, $in, $nin, $gt, $gte, $lt, $lte, $exists; and $and,
$or, $not to combine filters. $ne, $nin and $not also match documents
without the key.

The typed fields of emails, chats and tickets (``utils.record_fields``) are
filtered the same way, from ``documents.document_metadata``. A key of that
name in the user's metadata wins.
"""
import json
import math
import re
from typing import Any, Dict, List, Optional

from sqlalchemy import (Text, and_, case, cast, false, func, literal, literal_column, not_, or_,
                        true)
from sqlalchemy.dialects.postgresql import JSONB

from utils.record_fields import RECORD_FIELDS, RECORD_TYPE

from .db_schemes import Document

MAX_METADATA_KEYS = 64
MAX_METADATA_BYTES = 16 * 1024
MAX_LIST_ITEMS = 100
MAX_STRING_LENGTH = 4096
# Keys may not start with "$" (operators) or hold control characters.
_KEY = re.compile(r"^[^$\x00-\x1f][^\x00-\x1f]{0,127}$")

MAX_FILTER_DEPTH = 6
MAX_FILTER_CONDITIONS = 200
COMPARISONS = {"$gt": "__gt__", "$gte": "__ge__", "$lt": "__lt__", "$lte": "__le__"}
VALUE_OPERATORS = ("$eq", "$ne", "$in", "$nin", "$exists", *COMPARISONS)
LOGICAL_OPERATORS = ("$and", "$or", "$not")


def _is_scalar(value: Any) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    return value is None or isinstance(value, (str, int, bool))


def check_key(key: Any) -> str:
    if not isinstance(key, str) or not _KEY.match(key):
        raise ValueError(f"Invalid metadata key {key!r}: 1-128 characters, not starting "
                         "with '$'.")
    return key


def _check_string(value: Any) -> None:
    if isinstance(value, str) and len(value) > MAX_STRING_LENGTH:
        raise ValueError(f"Metadata strings are limited to {MAX_STRING_LENGTH} characters.")


def validate_metadata(metadata: Any) -> Dict[str, Any]:
    """A copy of ``metadata`` if it is valid user metadata, else ValueError."""
    if metadata is None:
        return {}
    if not isinstance(metadata, dict):
        raise ValueError("metadata must be a JSON object.")
    if len(metadata) > MAX_METADATA_KEYS:
        raise ValueError(f"metadata has more than {MAX_METADATA_KEYS} keys.")
    cleaned = {}
    for key, value in metadata.items():
        check_key(key)
        if isinstance(value, list):
            if len(value) > MAX_LIST_ITEMS:
                raise ValueError(f"metadata '{key}': lists are limited to {MAX_LIST_ITEMS} "
                                 "items.")
            if not all(_is_scalar(item) for item in value):
                raise ValueError(f"metadata '{key}': list items must be strings, numbers, "
                                 "booleans or null.")
            for item in value:
                _check_string(item)
            cleaned[key] = list(value)
        elif _is_scalar(value):
            _check_string(value)
            cleaned[key] = value
        else:
            raise ValueError(f"metadata '{key}': values must be strings, numbers, booleans, "
                             "null or lists of those (no nested objects).")
    if len(json.dumps(cleaned, ensure_ascii=False).encode()) > MAX_METADATA_BYTES:
        raise ValueError(f"metadata is larger than {MAX_METADATA_BYTES // 1024} KB.")
    return cleaned


def parse_metadata_json(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    """Metadata sent as a JSON string (a form or query field); None if empty."""
    if raw is None or not raw.strip():
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ValueError(f"metadata is not valid JSON: {error}")
    return validate_metadata(value)


# ------------------------- filters -------------------------

def _json_type(value: Any) -> Optional[str]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    return None


def validate_metadata_filter(expression: Any) -> Dict[str, Any]:
    """``expression`` if it is a valid filter, else ValueError (says where)."""
    count = [0]

    def check(node: Any, depth: int, path: str) -> None:
        if depth > MAX_FILTER_DEPTH:
            raise ValueError(f"metadata filter: nested deeper than {MAX_FILTER_DEPTH} levels.")
        if not isinstance(node, dict) or not node:
            raise ValueError(f"metadata filter{path}: expected a non-empty object.")
        for key, value in node.items():
            count[0] += 1
            if count[0] > MAX_FILTER_CONDITIONS:
                raise ValueError(f"metadata filter: more than {MAX_FILTER_CONDITIONS} "
                                 "conditions.")
            where = f"{path}.{key}" if path else f" '{key}'"
            if key in ("$and", "$or"):
                if not isinstance(value, list) or not value:
                    raise ValueError(f"metadata filter{where}: expected a non-empty list of "
                                     "filters.")
                for i, item in enumerate(value):
                    check(item, depth + 1, f"{where}[{i}]")
            elif key == "$not":
                check(value, depth + 1, where)
            elif isinstance(key, str) and key.startswith("$"):
                raise ValueError(f"metadata filter: unknown operator '{key}' (use "
                                 f"{', '.join(LOGICAL_OPERATORS)} to combine filters).")
            else:
                check_key(key)
                check_condition(value, where)

    def check_condition(value: Any, where: str) -> None:
        if isinstance(value, list):
            raise ValueError(f"metadata filter{where}: use {{\"$in\": [...]}} to match any of "
                             "several values.")
        if not isinstance(value, dict):
            if not _is_scalar(value):
                raise ValueError(f"metadata filter{where}: expected a string, number, boolean, "
                                 "null or an operator object.")
            return
        if not value:
            raise ValueError(f"metadata filter{where}: empty operator object.")
        for operator, operand in value.items():
            if operator not in VALUE_OPERATORS:
                raise ValueError(f"metadata filter{where}: unknown operator '{operator}' (use "
                                 f"{', '.join(VALUE_OPERATORS)}).")
            if operator in ("$eq", "$ne") and not _is_scalar(operand):
                raise ValueError(f"metadata filter{where}: {operator} takes a string, number, "
                                 "boolean or null.")
            if operator in ("$in", "$nin"):
                if not isinstance(operand, list) or not operand or \
                        len(operand) > MAX_LIST_ITEMS or \
                        not all(_is_scalar(item) for item in operand):
                    raise ValueError(f"metadata filter{where}: {operator} takes a list of 1-"
                                     f"{MAX_LIST_ITEMS} strings, numbers, booleans or nulls.")
            if operator in COMPARISONS and _json_type(operand) is None:
                raise ValueError(f"metadata filter{where}: {operator} takes a number or a "
                                 "string.")
            if operator == "$exists" and not isinstance(operand, bool):
                raise ValueError(f"metadata filter{where}: $exists takes true or false.")

    check(expression, 1, "")
    return expression


def is_record():
    """Whether a document has typed fields. As the partial index
    ``ix_documents_record_fields`` says it (no bound value), so that it is
    used. NULL for a document without any metadata of its own."""
    return Document.document_metadata.has_key(literal_column(f"'{RECORD_TYPE}'"))


def metadata_element(key: str):
    """The value of a metadata key: the user's, or else the typed field's."""
    if key not in RECORD_FIELDS:
        return Document.user_metadata[key]
    return case((Document.user_metadata.has_key(key), Document.user_metadata[key]),
                (is_record(), Document.document_metadata[key]))


def _not(condition):
    """The condition does not hold; also when it is NULL."""
    return not_(func.coalesce(condition, false()))


def _holds(column: Any, key: str, value: Any):
    """The key's value is ``value``, or a list holding it (GIN indexed)."""
    if value is None:
        return column.contains({key: None})
    return or_(column.contains({key: value}), column.contains({key: [value]}))


def _equals(key: str, value: Any):
    own = _holds(Document.user_metadata, key, value)
    if key not in RECORD_FIELDS:
        return own
    return or_(own, and_(is_record(), _holds(Document.document_metadata, key, value),
                         not_(Document.user_metadata.has_key(key))))


def _exists(key: str):
    own = Document.user_metadata.has_key(key)
    if key not in RECORD_FIELDS:
        return own
    return or_(own, and_(is_record(), Document.document_metadata.has_key(key)))


def _compare(key: str, operator: str, value: Any):
    """``key <op> value`` for keys holding the same JSON type (numbers compare
    as numbers, strings by the database collation); false otherwise."""
    element = metadata_element(key)
    operand = cast(literal(json.dumps(value), Text), JSONB)
    condition = and_(func.jsonb_typeof(element) == _json_type(value),
                     getattr(element, COMPARISONS[operator])(operand))
    # A missing key gives NULL: make it false, so $not of it holds.
    return func.coalesce(condition, false())


def _condition(key: str, value: Any):
    if not isinstance(value, dict):
        return _equals(key, value)
    parts = []
    for operator, operand in value.items():
        if operator == "$eq":
            parts.append(_equals(key, operand))
        elif operator == "$ne":
            parts.append(_not(_equals(key, operand)))
        elif operator == "$in":
            parts.append(or_(*[_equals(key, item) for item in operand]))
        elif operator == "$nin":
            parts.append(_not(or_(*[_equals(key, item) for item in operand])))
        elif operator == "$exists":
            parts.append(_exists(key) if operand else _not(_exists(key)))
        else:
            parts.append(_compare(key, operator, operand))
    return and_(*parts)


def metadata_filter_condition(expression: Dict[str, Any]):
    """SQL for a filter (validated with ``validate_metadata_filter`` first)."""
    parts: List[Any] = []
    for key, value in expression.items():
        if key == "$and":
            parts.append(and_(*[metadata_filter_condition(item) for item in value]))
        elif key == "$or":
            parts.append(or_(*[metadata_filter_condition(item) for item in value]))
        elif key == "$not":
            parts.append(_not(metadata_filter_condition(value)))
        else:
            parts.append(_condition(key, value))
    return and_(true(), *parts) if len(parts) != 1 else parts[0]
