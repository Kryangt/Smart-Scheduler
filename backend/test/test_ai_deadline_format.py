import pytest
from fastapi import HTTPException
from backend.app.services.ai_assistance_service import _validate_deadlines

@pytest.mark.parametrize("deadline", ["December 17, 2026", "2026-02-30", "2026-12-17T12:00:00", "2026-1-7"])
def test_invalid_generated_deadline_rejected(deadline):
    with pytest.raises(HTTPException) as error:
        _validate_deadlines({"sub_tasks": [{"deadline": deadline}]})
    assert error.value.status_code == 422

def test_valid_date_and_unknown_clarification_deadline():
    _validate_deadlines({"known_info": {"deadline": None}})
    _validate_deadlines({"sub_tasks": [{"deadline": "2026-12-17"}]})
