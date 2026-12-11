import json
from datetime import datetime
from pathlib import Path

import pytest


@pytest.fixture
def example():
    return json.loads((Path(__file__).parent / 'fixtures/person_meeting.json').read_text(encoding='utf-8'))


@pytest.fixture
def setup_service(tmp_path, example):
    from cham.models import MemoryDraft, Principal
    from cham.service import MemoryService

    now = datetime.fromisoformat(example['now'])
    service = MemoryService(tmp_path / 'synthetic.sqlite3', clock=lambda: now)
    return service, Principal(user_id='user-a'), MemoryDraft.model_validate_json(json.dumps(example['draft']))


def counts(service):
    with service.storage.connect() as connection:
        return tuple(connection.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                     for table in ('memories', 'memory_history', 'request_results'))
