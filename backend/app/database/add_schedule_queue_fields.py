"""Add queue fields; run: python -m backend.app.database.add_schedule_queue_fields."""
from sqlalchemy import inspect, text
from backend.app.database.connection import get_migration_engine
from backend.app.database.add_schedule_block_sync_fields import migrate as migrate_blocks


def migrate(engine):
    migrate_blocks(engine)
    additions = {
        "users": {"schedule_owner": "VARCHAR(64)"},
        "schedule_operations": {
            "request_json": "JSON", "session_id": "VARCHAR(128)",
            "retry_count": "INTEGER NOT NULL DEFAULT 0",
            "next_attempt_at": "TIMESTAMP", "last_error": "JSON",
        },
    }
    with engine.begin() as connection:
        for table, fields in additions.items():
            columns = {column["name"] for column in inspect(connection).get_columns(table)}
            for name, sql_type in fields.items():
                if name not in columns:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))
        connection.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_schedule_operations_user_order ON schedule_operations (user_id, id)"
        ))


if __name__ == "__main__":
    migrate(get_migration_engine())
