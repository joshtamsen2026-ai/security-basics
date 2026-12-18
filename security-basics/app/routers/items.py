"""Items API: sanitized input and SQL-injection-safe database access.

Items are stored in an in-memory SQLite database (Python standard library),
so every query below is a real, parameterized SQL statement.
"""

import re
import sqlite3
from threading import Lock
from typing import Annotated

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

router = APIRouter(tags=["items"])

# --------------------------------------------------------------------------
# Input sanitization (prevents stored XSS)
# --------------------------------------------------------------------------

# An HTML tag, comment or declaration: "<" followed by a letter, "/", "!" or
# "?", up to the next ">". Plain text such as "5 < 6" or "<3" is left
# untouched. A tag that is never closed (e.g. "<img src=x onerror=alert(1)")
# is removed to the end of the text, as a browser would swallow it.
_HTML_TAG = re.compile(r"</?[a-zA-Z!?][^>]*(?:>|\Z)")


def strip_html(text: str) -> str:
    """Remove HTML tags, keeping the text between them.

    "<script>alert(1)</script>" becomes "alert(1)": without its tags, that is
    plain text that a browser displays and never runs.

    Removal repeats until nothing changes, so fragments that reassemble into
    a new tag once an inner tag is removed (e.g. "<<b>script>") are removed
    as well.
    """
    previous = None
    while text != previous:
        previous = text
        text = _HTML_TAG.sub("", text)
    return text


class ItemCreate(BaseModel):
    """Request body for ``POST /items``. Text fields are sanitized on input."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"name": "Widget", "description": "A small blue widget."}]
        }
    )

    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)

    @field_validator("name", "description", mode="before")
    @classmethod
    def sanitize_text(cls, value: object) -> object:
        """Strip HTML tags and surrounding whitespace before validation.

        Running *before* validation means the length limits apply to the
        cleaned text, so a name made only of tags (or spaces) is rejected as
        empty. Non-string values are passed through and rejected by the
        normal type validation.
        """
        if isinstance(value, str):
            return strip_html(value).strip()
        return value


class Item(BaseModel):
    """An item as stored and returned by the API."""

    id: int
    name: str
    description: str | None


# --------------------------------------------------------------------------
# Database
#
# One shared in-memory connection. FastAPI runs these ``def`` endpoints in a
# thread pool, so every use of the connection is serialized by ``_db_lock``.
# --------------------------------------------------------------------------

_db_lock = Lock()
_connection = sqlite3.connect(":memory:", check_same_thread=False)
_connection.row_factory = sqlite3.Row


def reset_database() -> None:
    """Drop and recreate the items table (also used to isolate tests)."""
    with _db_lock:
        _connection.executescript(
            """
            DROP TABLE IF EXISTS items;
            CREATE TABLE items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT
            );
            """
        )


reset_database()


def _escape_like(text: str) -> str:
    r"""Escape LIKE wildcards so user text matches literally ("%" is not "any")."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# --------------------------------------------------------------------------
# Endpoints
# --------------------------------------------------------------------------


@router.get(
    "",
    summary="List items",
    description=(
        "Returns all items, oldest first. Optionally filter by `search`, a "
        "case-insensitive substring of the name, matched literally."
    ),
)
def list_items(
    search: Annotated[
        str | None,
        Query(max_length=100, description="Only items whose name contains this."),
    ] = None,
) -> list[Item]:
    # WHY PARAMETERIZED QUERIES PREVENT SQL INJECTION
    #
    # VULNERABLE: building the SQL text out of user input. The input becomes
    # part of the SQL *code*, so a quote character can end the string literal
    # and the rest of the input runs as SQL:
    #
    #     query = f"SELECT * FROM items WHERE name = '{name}'"
    #     connection.execute(query)
    #
    #     name = "' OR '1'='1"
    #       -> SELECT * FROM items WHERE name = '' OR '1'='1'
    #          (the filter is bypassed: every row is returned)
    #     name = "' UNION SELECT name, sql, NULL FROM sqlite_master --"
    #       -> SELECT * FROM items WHERE name = ''
    #          UNION SELECT name, sql, NULL FROM sqlite_master --'
    #          (the database schema is returned to the attacker)
    #
    # SAFE: a placeholder (?) in fixed SQL text, with the value passed
    # separately. The database compiles the statement *first* and only then
    # binds the value as pure data, so no input, quotes and all, can change
    # the structure of the query; it can only be the value compared against:
    #
    #     connection.execute("SELECT * FROM items WHERE name = ?", (name,))
    #
    #     name = "' OR '1'='1"  ->  finds items literally named "' OR '1'='1"
    #
    # Below, both SQL strings are constants; user input only ever travels in
    # the parameters tuple. LIKE wildcards in the input are also escaped, so a
    # search for "%" finds names containing "%" instead of matching everything.
    if search is None:
        sql = "SELECT id, name, description FROM items ORDER BY id"
        params: tuple[str, ...] = ()
    else:
        sql = (
            "SELECT id, name, description FROM items "
            "WHERE name LIKE ? ESCAPE '\\' ORDER BY id"
        )
        params = (f"%{_escape_like(search)}%",)

    with _db_lock:
        rows = _connection.execute(sql, params).fetchall()
    return [Item(**dict(row)) for row in rows]


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Create an item",
    description=(
        "Creates an item. HTML tags (such as `<script>`) and surrounding "
        "whitespace are removed from `name` and `description` before "
        "validation, preventing stored XSS."
    ),
)
def create_item(item: ItemCreate) -> Item:
    with _db_lock:
        cursor = _connection.execute(
            "INSERT INTO items (name, description) VALUES (?, ?)",
            (item.name, item.description),
        )
        _connection.commit()
    if cursor.lastrowid is None:  # pragma: no cover - always set after INSERT
        raise RuntimeError("SQLite did not report the new item's id.")
    return Item(id=cursor.lastrowid, name=item.name, description=item.description)
