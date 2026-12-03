"""Add sync columns to existing blocks.

Run: python -m backend.app.database.add_schedule_block_sync_fields
Existing tasks/blocks remain unchanged. An old sync table, if present, is copied
into blocks but retained; this migration never drops tables or records.
"""
from sqlalchemy import inspect, text, MetaData, Table, select
from backend.app.database.connection import get_migration_engine
from backend.app.models.Schedule_Operation import ScheduleOperation


def migrate(engine):
    with engine.begin() as connection:
        ScheduleOperation.__table__.create(bind=connection, checkfirst=True)
        columns = {column["name"] for column in inspect(connection).get_columns("schedule_blocks")}
        additions = {
            "operation_id": "INTEGER REFERENCES schedule_operations(id)",
            "google_calendar_id": "VARCHAR",
            "google_event_id": "VARCHAR(64)",
            "sync_status": "VARCHAR(24)",
            "google_event_body": "JSON",
        }
        for name, sql_type in additions.items():
            if name not in columns:
                connection.execute(text(f"ALTER TABLE schedule_blocks ADD COLUMN {name} {sql_type}"))
        if inspect(connection).has_table("calendar_sync_items"):
            metadata = MetaData()
            previous = Table("calendar_sync_items", metadata, autoload_with=connection)
            blocks = Table("schedule_blocks", metadata, autoload_with=connection)
            for row in connection.execute(select(previous)).mappings():
                connection.execute(blocks.update().where(
                    blocks.c.id == row["block_id"], blocks.c.google_event_id.is_(None),
                ).values(operation_id=row["operation_id"], google_calendar_id=row["calendar_id"],
                         google_event_id=row["google_event_id"], sync_status=row["status"],
                         google_event_body=row["event_body"]))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_schedule_blocks_operation_id ON schedule_blocks (operation_id)"))
        connection.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_schedule_blocks_google_event ON schedule_blocks (google_calendar_id, google_event_id)"))


if __name__ == "__main__":
    migrate(get_migration_engine())
