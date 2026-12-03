"""Add only the idempotency table: python -m backend.app.database.add_schedule_operations"""
from backend.app.database.connection import get_migration_engine
from backend.app.models.Schedule_Operation import ScheduleOperation

if __name__ == "__main__":
    ScheduleOperation.__table__.create(bind=get_migration_engine(), checkfirst=True)
