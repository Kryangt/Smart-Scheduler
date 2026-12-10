from sqlalchemy import Column, Integer, String, JSON, DateTime, UniqueConstraint
from backend.app.database.base import Base


class ScheduleOperation(Base):
    __tablename__ = "schedule_operations"
    __table_args__ = (UniqueConstraint("user_id", "operation_type", "idempotency_key"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, nullable=False)
    operation_type = Column(String(80), nullable=False)
    idempotency_key = Column(String(128), nullable=False)
    request_hash = Column(String(64), nullable=False)
    status = Column(String(24), nullable=False)
    response_json = Column(JSON)
    request_json = Column(JSON)
    session_id = Column(String(128))
    retry_count = Column(Integer, nullable=False, default=0, server_default="0")
    next_attempt_at = Column(DateTime)
    last_error = Column(JSON)
