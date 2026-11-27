"""User metadata and metadata filters: validation, and the SQL they compile to."""
import pytest
from sqlalchemy.dialects import postgresql

from models.metadata_filter import (MAX_METADATA_KEYS, metadata_filter_condition,
                                    parse_metadata_json, validate_metadata,
                                    validate_metadata_filter)


def test_valid_metadata_is_copied():
    value = {"team": "legal", "year": 2025, "score": 0.5, "draft": False, "owner": None,
             "tags": ["a", 1, None]}
    cleaned = validate_metadata(value)
    assert cleaned == value and cleaned is not value
    assert validate_metadata(None) == {}


@pytest.mark.parametrize("bad, message", [
    ([1, 2], "JSON object"),
    ({"$team": 1}, "Invalid metadata key"),
    ({"": 1}, "Invalid metadata key"),
    ({"k" * 129: 1}, "Invalid metadata key"),
    ({"nested": {"a": 1}}, "no nested objects"),
    ({"tags": [[1]]}, "list items"),
    ({"tags": list(range(101))}, "100 items"),
    ({"text": "x" * 5000}, "4096 characters"),
    ({"nan": float("nan")}, "values must be"),
    ({f"k{i}": i for i in range(MAX_METADATA_KEYS + 1)}, "more than"),
    ({f"k{i}": "x" * 4000 for i in range(5)}, "KB"),
])
def test_invalid_metadata(bad, message):
    with pytest.raises(ValueError, match=message):
        validate_metadata(bad)


def test_parse_metadata_json():
    assert parse_metadata_json(None) is None
    assert parse_metadata_json("  ") is None
    assert parse_metadata_json('{"a": [1, "b"]}') == {"a": [1, "b"]}
    with pytest.raises(ValueError, match="not valid JSON"):
        parse_metadata_json("{a: 1}")
    with pytest.raises(ValueError, match="JSON object"):
        parse_metadata_json("[1]")


@pytest.mark.parametrize("expression", [
    {"team": "legal"},
    {"team": None},
    {"year": {"$gte": 2024, "$lt": 2026}},
    {"tags": {"$in": ["hr", "legal"]}, "draft": {"$ne": True}},
    {"owner": {"$exists": False}},
    {"$or": [{"team": "legal"}, {"$and": [{"year": 2020}, {"name": {"$gt": "m"}}]}]},
    {"$not": {"team": {"$nin": ["a"]}}},
])
def test_valid_filters(expression):
    assert validate_metadata_filter(expression) is expression
    sql = str(metadata_filter_condition(expression).compile(dialect=postgresql.dialect()))
    assert "user_metadata" in sql


@pytest.mark.parametrize("bad, message", [
    ({}, "non-empty object"),
    ("team", "non-empty object"),
    ({"team": ["a", "b"]}, r"\$in"),
    ({"team": {"$regex": "a"}}, "unknown operator"),
    ({"$where": "1"}, "unknown operator"),
    ({"team": {}}, "empty operator"),
    ({"team": {"$in": []}}, r"\$in takes"),
    ({"year": {"$gt": True}}, "number or a string"),
    ({"year": {"$gt": [1]}}, "number or a string"),
    ({"x": {"$exists": 1}}, "true or false"),
    ({"x": {"$eq": {"a": 1}}}, r"\$eq takes"),
    ({"$or": []}, "non-empty list"),
    ({"$and": {"a": 1}}, "non-empty list"),
    ({"x": {"nested": 1}}, "unknown operator"),
])
def test_invalid_filters(bad, message):
    with pytest.raises(ValueError, match=message):
        validate_metadata_filter(bad)


def test_filter_depth_and_size_limits():
    deep = {"a": 1}
    for _ in range(7):
        deep = {"$not": deep}
    with pytest.raises(ValueError, match="deeper"):
        validate_metadata_filter(deep)
    with pytest.raises(ValueError, match="more than 200"):
        validate_metadata_filter({"$and": [{f"k{i}": i} for i in range(201)]})


def test_retrieval_filters_model_checks_metadata():
    from pydantic import ValidationError

    from routes.schemas.retrieval import RetrievalFiltersModel

    filters = RetrievalFiltersModel(metadata={"team": "legal"}, sources=["url"],
                                    external_ids=["https://example.com/"]).to_filters()
    assert filters.filters_documents
    assert filters.metadata == {"team": "legal"} and filters.sources == ["url"]
    with pytest.raises(ValidationError, match="unknown operator"):
        RetrievalFiltersModel(metadata={"team": {"$regex": "x"}})
    with pytest.raises(ValidationError):
        RetrievalFiltersModel(sources=["ftp"])
