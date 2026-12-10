import pytest
from sqlalchemy import create_engine, text, inspect
from backend.app.database.add_schedule_block_sync_fields import migrate


@pytest.mark.parametrize("old_sync_table", [False, True])
def test_additive_migration_preserves_rows_and_can_repeat(old_sync_table):
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE schedule_blocks (id INTEGER PRIMARY KEY, status VARCHAR)"))
        conn.execute(text("INSERT INTO schedule_blocks VALUES (1, 'pending_sync')"))
        if old_sync_table:
            conn.execute(text("CREATE TABLE calendar_sync_items (id INTEGER PRIMARY KEY, block_id INTEGER, operation_id INTEGER, calendar_id VARCHAR, google_event_id VARCHAR, status VARCHAR, event_body JSON)"))
            conn.execute(text("INSERT INTO calendar_sync_items VALUES (1, 1, 3, 'primary', 'abc', 'PENDING_SYNC', :body)"), {"body": '{"summary": "Keep me"}'})
    migrate(engine)
    migrate(engine)
    with engine.connect() as conn:
        row = conn.execute(text("SELECT * FROM schedule_blocks")).mappings().one()
        assert row["id"] == 1 and row["status"] == "pending_sync"
        if old_sync_table:
            assert row["google_event_id"] == "abc"
            assert row["operation_id"] == 3
            assert row["sync_status"] == "PENDING_SYNC"
            assert "Keep me" in row["google_event_body"]
            assert inspect(conn).has_table("calendar_sync_items")
        else:
            assert row["sync_status"] is None
            assert not inspect(conn).has_table("calendar_sync_items")
    engine.dispose()
