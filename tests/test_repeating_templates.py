"""Repeating templates stay out of reads unless asked for.

Things keeps the template of a repeating to-do or project open forever and
generates a dated copy from it each time it repeats. A repeating *project*
template's to-dos have no recurrence columns of their own, so a read that only
checks ``rt1_recurrenceRule`` on the to-do returns every step twice: once from
the template, once from today's copy. The fixture below mirrors that shape.
"""

import pytest
from fastmcp.exceptions import ToolError

from tests.conftest import tool_text
from tests.test_sqlite_reader_checklist import _insert_task, test_db  # noqa: F401
from things_mcp import reader as db
from things_mcp.sqlite_reader import (
    START_ANYTIME,
    START_SOMEDAY,
    TYPE_HEADING,
    TYPE_PROJECT,
    ThingsSQLiteReader,
)

pytestmark = [pytest.mark.unit]

RULE = "<plist>recurrence</plist>"  # any non-NULL value marks a template


@pytest.fixture
def review_db(test_db):  # noqa: F811
    """A repeating Daily Review project, its template, and an ordinary to-do."""
    conn, db_path = test_db
    # The template project and its steps (one directly, one under a heading).
    _insert_task(
        conn,
        "tmpl-proj",
        "Daily Review",
        type=TYPE_PROJECT,
        start=START_SOMEDAY,
        rt1_recurrenceRule=RULE,
    )
    _insert_task(conn, "tmpl-step", "Clear Things Inbox", project="tmpl-proj")
    _insert_task(conn, "tmpl-head", "Evening", type=TYPE_HEADING, project="tmpl-proj")
    _insert_task(conn, "tmpl-head-step", "Journal", heading="tmpl-head")
    # A repeating to-do template.
    _insert_task(
        conn, "tmpl-todo", "Drink water", start=START_SOMEDAY, rt1_recurrenceRule=RULE
    )
    # Today's generated copy of the project, with the same step titles.
    _insert_task(conn, "inst-proj", "Daily Review", type=TYPE_PROJECT)
    _insert_task(conn, "inst-step", "Clear Things Inbox", project="inst-proj")
    _insert_task(conn, "inst-head", "Evening", type=TYPE_HEADING, project="inst-proj")
    _insert_task(conn, "inst-head-step", "Journal", heading="inst-head")
    # Something unrelated.
    _insert_task(conn, "plain", "Buy milk", start=START_ANYTIME)
    return ThingsSQLiteReader(db_path)


TEMPLATE_IDS = {"tmpl-step", "tmpl-head-step", "tmpl-todo"}
COPY_IDS = {"inst-step", "inst-head-step"}


def _ids(rows):
    return {r["uuid"] for r in rows}


class TestReader:
    def test_todos_hide_templates_and_their_steps(self, review_db):
        assert _ids(review_db.get_todos()) == COPY_IDS | {"plain"}

    def test_todos_include_templates_on_request(self, review_db):
        rows = review_db.get_todos(include_repeating_templates=True)
        assert _ids(rows) == TEMPLATE_IDS | COPY_IDS | {"plain"}

    def test_project_filter_on_template_needs_the_flag(self, review_db):
        assert review_db.get_todos(project="tmpl-proj") == []
        rows = review_db.get_todos(
            project="tmpl-proj", include_repeating_templates=True
        )
        assert _ids(rows) == {"tmpl-step", "tmpl-head-step"}

    def test_anytime(self, review_db):
        anytime = _ids(review_db.get_anytime())
        assert COPY_IDS | {"plain"} <= anytime
        assert not anytime & {"tmpl-step", "tmpl-head-step", "tmpl-head"}
        with_templates = _ids(review_db.get_anytime(include_repeating_templates=True))
        assert {"tmpl-step", "tmpl-head-step", "tmpl-head"} <= with_templates

    def test_someday_hides_template_todo(self, review_db):
        assert "tmpl-todo" not in _ids(review_db.get_someday())
        assert "tmpl-todo" in _ids(
            review_db.get_someday(include_repeating_templates=True)
        )

    def test_search(self, review_db):
        assert _ids(review_db.search("Journal")) == {"inst-head-step"}
        rows = review_db.search("Journal", include_repeating_templates=True)
        assert _ids(rows) == {"inst-head-step", "tmpl-head-step"}

    def test_projects(self, review_db):
        assert _ids(review_db.get_projects()) == {"inst-proj"}
        rows = review_db.get_projects(include_repeating_templates=True)
        assert _ids(rows) == {"inst-proj", "tmpl-proj"}


@pytest.fixture
def facade(review_db, monkeypatch):
    """Point the ``reader`` facade (what tools call) at the fixture database."""
    monkeypatch.setattr(db, "_reader", review_db)
    monkeypatch.setattr(db, "_merge_overlay", lambda rows, **_: rows)
    return review_db


class TestFacade:
    def test_hidden_by_default(self, facade):
        assert _ids(db.todos(status="incomplete")) == COPY_IDS | {"plain"}

    def test_scoped_toggle(self, facade):
        with db.repeating_templates(True):
            assert TEMPLATE_IDS <= _ids(db.todos(status="incomplete"))
        assert not TEMPLATE_IDS & _ids(db.todos(status="incomplete"))

    def test_title_match_is_unique_without_templates(self, facade):
        from things_mcp.tools_gtd_organize import _resolve_task_by_title

        assert _resolve_task_by_title("Clear Things Inbox") == "inst-step"
        with db.repeating_templates(True), pytest.raises(ToolError, match="Found 2"):
            _resolve_task_by_title("Clear Things Inbox")


def _tool(name):
    from things_mcp.fast_server import mcp

    return mcp._local_provider._components[f"tool:{name}@"]


class TestTools:
    TOOLS = (
        "get-tasks",
        "search-tasks",
        "get-project",
        "get-projects",
        "daily-review",
        "weekly-review",
        "focus-mode",
        "bulk-complete",
        "modify-task",
    )

    @pytest.mark.parametrize("name", TOOLS)
    def test_flag_in_schema_defaults_off(self, name):
        prop = _tool(name).parameters["properties"]["include_repeating_templates"]
        assert (prop["type"], prop["default"]) == ("boolean", False)

    @pytest.mark.asyncio
    async def test_get_tasks_anytime(self, facade):
        get_tasks = _tool("get-tasks").fn
        data = (await get_tasks(view="anytime")).structured_content["data"]
        steps = sorted(t["uuid"] for t in data if t["type"] == "to-do")
        assert steps == ["inst-head-step", "inst-step", "plain"]
        data = (
            await get_tasks(view="anytime", include_repeating_templates=True)
        ).structured_content["data"]
        assert {t["uuid"] for t in data} >= {"tmpl-step", "tmpl-head-step"}

    @pytest.mark.asyncio
    async def test_search_tasks(self, facade):
        search = _tool("search-tasks").fn
        data = (await search(query="Clear Things")).structured_content["data"]
        assert [t["uuid"] for t in data] == ["inst-step"]

    @pytest.mark.asyncio
    async def test_flag_does_not_leak_past_the_call(self, facade):
        search = _tool("search-tasks").fn
        await search(query="Journal", include_repeating_templates=True)
        data = (await search(query="Journal")).structured_content["data"]
        assert [t["uuid"] for t in data] == ["inst-head-step"]

    @pytest.mark.asyncio
    async def test_bulk_complete_title_match_with_flag_is_ambiguous(self, facade):
        bulk_complete = _tool("bulk-complete").fn
        with pytest.raises(ToolError, match="Found 2"):
            await bulk_complete(
                task_title="Clear Things Inbox", include_repeating_templates=True
            )

    @pytest.mark.asyncio
    async def test_get_projects(self, facade):
        get_projects = _tool("get-projects").fn
        text = tool_text(await get_projects())
        assert "inst-proj" in text and "tmpl-proj" not in text
        text = tool_text(await get_projects(include_repeating_templates=True))
        assert "tmpl-proj" in text
