from sqlalchemy import Column, Integer, DateTime, ForeignKey, String, JSON, UniqueConstraint
from sqlalchemy.orm import relationship
from backend.app.database.base import Base
from backend.app.models.Schedule_Operation import ScheduleOperation  # noqa: F401


class Scheduled_Blocks(Base):
    __tablename__ = "schedule_blocks"
    __table_args__ = (UniqueConstraint("google_calendar_id", "google_event_id"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    task_id = Column(Integer, ForeignKey("tasks.id"))

    start_time = Column(DateTime)
    end_time = Column(DateTime)

    status = Column(String)  # scheduled / canceled / moved

    created_at = Column(DateTime)

    # Durable Google synchronization data belongs to this scheduled time block.
    operation_id = Column(Integer, ForeignKey("schedule_operations.id"), index=True)
    google_calendar_id = Column(String)
    google_event_id = Column(String(64))
    sync_status = Column(String(24))  # PENDING_SYNC / SYNCED; null for legacy blocks
    google_event_body = Column(JSON)

    # relationships
    user = relationship("User", back_populates="schedule_blocks")
    task = relationship("Task", back_populates="schedule_blocks")
    action_logs = relationship("ActionLog", back_populates="schedule_block")