"""Tests for the items router: sanitization, CRUD behaviour and SQL safety."""

import pytest
from fastapi.testclient import TestClient

from app.routers.items import strip_html


def create(client: TestClient, name: str, description: str | None = None) -> dict:
    response = client.post("/items", json={"name": name, "description": description})
    assert response.status_code == 201, response.text
    return response.json()


# --------------------------------------------------------------------------
# strip_html (unit tests)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param("Plain text", "Plain text", id="plain-text-unchanged"),
        pytest.param("<b>Bold</b> move", "Bold move", id="simple-tags"),
        # Only the tags go; the text between them stays, as inert plain text.
        pytest.param("<script>alert(1)</script>Hi", "alert(1)Hi", id="script-tags"),
        pytest.param("<SCRIPT >x</SCRIPT >Hi", "xHi", id="uppercase-script"),
        pytest.param("<style>body{}</style>Hi", "body{}Hi", id="style-tags"),
        pytest.param("<script>never closed", "never closed", id="unclosed-script"),
        pytest.param("Hi <img src=x onerror=alert(1)>", "Hi ", id="img-onerror"),
        pytest.param("Hi <img src=x onerror=alert(1)", "Hi ", id="unclosed-tag"),
        pytest.param("<!-- note -->Hi", "Hi", id="comment"),
        pytest.param(
            "<scr<script>ipt>alert(1)</script>Hi", "ipt>alert(1)Hi", id="nested-trick"
        ),
        pytest.param(
            "<<b>script>alert(1)<</b>/script>Hi", "alert(1)Hi", id="reassembly"
        ),
        pytest.param("5 < 6 and 7 > 3", "5 < 6 and 7 > 3", id="comparison-kept"),
        pytest.param("I <3 tea", "I <3 tea", id="heart-kept"),
        pytest.param("&lt;b&gt;", "&lt;b&gt;", id="entities-kept-literal"),
    ],
)
def test_strip_html(raw: str, expected: str) -> None:
    assert strip_html(raw) == expected


# --------------------------------------------------------------------------
# POST /items
# --------------------------------------------------------------------------


def test_create_item_returns_created_item(client: TestClient) -> None:
    response = client.post(
        "/items", json={"name": "Widget", "description": "A small widget."}
    )

    assert response.status_code == 201
    assert response.json() == {
        "id": 1,
        "name": "Widget",
        "description": "A small widget.",
    }


def test_description_is_optional(client: TestClient) -> None:
    assert create(client, "Widget")["description"] is None


def test_script_tags_are_stripped_from_name(client: TestClient) -> None:
    """The assignment's sanitization check."""
    item = create(client, "<script>alert('xss')</script>Widget")

    assert item["name"] == "alert('xss')Widget"
    assert "<script>" not in client.get("/items").text  # stored sanitized


def test_name_of_only_a_script_element_keeps_its_text(client: TestClient) -> None:
    item = create(client, "<script>alert(1)</script>")

    assert item["name"] == "alert(1)"


def test_name_and_description_are_sanitized_and_trimmed(client: TestClient) -> None:
    item = create(
        client,
        "   <b>Super</b> <i>Widget</i>   ",
        "  <p>Great <em>value</em></p>\n",
    )

    assert item["name"] == "Super Widget"
    assert item["description"] == "Great value"


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({}, id="missing-name"),
        pytest.param({"name": ""}, id="empty-name"),
        pytest.param({"name": "   "}, id="whitespace-name"),
        pytest.param({"name": "<b></b>"}, id="only-tags-name"),
        pytest.param({"name": "x" * 101}, id="name-too-long"),
        pytest.param({"name": 123}, id="non-string-name"),
        pytest.param({"name": "Ok", "description": "x" * 501}, id="long-description"),
        pytest.param({"name": "Ok", "description": ["a"]}, id="non-string-description"),
    ],
)
def test_invalid_item_is_rejected(client: TestClient, payload: dict) -> None:
    response = client.post("/items", json=payload)

    assert response.status_code == 422
    assert client.get("/items").json() == []  # nothing was stored


def test_length_limit_applies_to_sanitized_text(client: TestClient) -> None:
    """100 characters of text wrapped in tags is still a valid name."""
    item = create(client, f"<b>{'x' * 100}</b>")

    assert item["name"] == "x" * 100


# --------------------------------------------------------------------------
# GET /items
# --------------------------------------------------------------------------


def test_list_items_empty(client: TestClient) -> None:
    response = client.get("/items")

    assert response.status_code == 200
    assert response.json() == []


def test_list_items_returns_items_in_creation_order(client: TestClient) -> None:
    create(client, "First")
    create(client, "Second")

    names = [item["name"] for item in client.get("/items").json()]

    assert names == ["First", "Second"]


def test_search_filters_by_name_case_insensitively(client: TestClient) -> None:
    create(client, "Red Apple")
    create(client, "Green Pear")

    response = client.get("/items", params={"search": "apple"})

    assert [item["name"] for item in response.json()] == ["Red Apple"]


def test_search_is_too_long(client: TestClient) -> None:
    assert client.get("/items", params={"search": "x" * 101}).status_code == 422


# --------------------------------------------------------------------------
# SQL injection
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "attack",
    [
        "' OR '1'='1",
        "%' OR 1=1 --",
        "' UNION SELECT name, sql, NULL FROM sqlite_master --",
    ],
)
def test_injection_in_search_is_treated_as_plain_text(
    client: TestClient, attack: str
) -> None:
    create(client, "Widget")

    response = client.get("/items", params={"search": attack})

    assert response.status_code == 200
    assert response.json() == []  # no row bypass, no schema leak


def test_drop_table_attempt_does_not_affect_database(client: TestClient) -> None:
    create(client, "Widget")

    client.get("/items", params={"search": "'; DROP TABLE items; --"})
    stored_attack = create(client, "'); DROP TABLE items; --")

    names = [item["name"] for item in client.get("/items").json()]
    assert names == ["Widget", "'); DROP TABLE items; --"]
    assert stored_attack["name"] == "'); DROP TABLE items; --"  # stored as data


@pytest.mark.parametrize(("wildcard", "match"), [("%", "100% Cotton"), ("_", "a_b")])
def test_like_wildcards_in_search_match_literally(
    client: TestClient, wildcard: str, match: str
) -> None:
    create(client, match)
    create(client, "Wool")

    response = client.get("/items", params={"search": wildcard})

    assert [item["name"] for item in response.json()] == [match]
