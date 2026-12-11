"""Local calendar and durable in-app cards. No scheduler or external delivery."""
import json
from datetime import UTC, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from .models import ChamError, ContextEvent, InAppNotice, Principal, Revision, ScheduleInput
from .service import _context, _id, _owned, _validated

KST = ZoneInfo('Asia/Seoul')


def _input(value):
    if isinstance(value, ScheduleInput):
        return ScheduleInput.model_validate(value)
    return ScheduleInput.model_validate_json(json.dumps(value, ensure_ascii=False))


def _start(draft):
    if draft.start_time is None:
        return None
    try:
        return datetime.combine(draft.scheduled_date, draft.start_time, tzinfo=KST).astimezone(UTC)
    except (OverflowError, ValueError):
        raise ChamError('validation_error') from None


class ScheduleService:
    def __init__(self, engine):
        self.engine = engine

    @_validated
    def create_schedule(self, principal, payload, request_id):
        draft = _input(payload)

        def create(connection, user, now):
            start = _start(draft)
            event = ContextEvent(id=str(uuid4()), user_id=user, event_type='person_meeting',
                                 people=draft.people, starts_at=start, ends_at=None, observed_at=now,
                                 source='local_schedule', title=draft.title, scheduled_date=draft.scheduled_date,
                                 status='active', revision=1)
            connection.execute('''INSERT INTO context_events
                (user_id,id,event_type,people_json,starts_at,ends_at,observed_at,status,revision,
                 source,title,scheduled_date,timezone,reminder_generation)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (user,event.id,event.event_type,json.dumps(event.people),start.isoformat() if start else None,
                 None,now.isoformat(),'active',1,'local_schedule',draft.title,draft.scheduled_date.isoformat(),
                 'Asia/Seoul',1))
            return event

        return self.engine._write(principal,'create_schedule',request_id,draft.model_dump(mode='json'),ContextEvent,create)

    @_validated
    def list_schedules(self, principal):
        user = Principal.model_validate(principal).user_id
        with self.engine.storage.transaction() as connection:
            rows = connection.execute("SELECT * FROM context_events WHERE user_id=? AND source='local_schedule' ORDER BY scheduled_date, starts_at IS NULL, starts_at, id", (user,))
            return [_context(row) for row in rows]

    @_validated
    def update_schedule(self, principal, context_id, payload, expected_revision, request_id):
        context_id = _id(context_id)
        draft = _input(payload)
        revision = Revision(expected_revision=expected_revision).expected_revision

        def update(connection,user,now):
            old = self._schedule(connection,user,context_id)
            if old.revision != revision:
                raise ChamError('revision_conflict')
            if old.status != 'active':
                raise ChamError('invalid_transition')
            start = _start(draft)
            changed_time = old.starts_at != start or old.scheduled_date != draft.scheduled_date
            generation = old.reminder_generation + int(changed_time)
            connection.execute('''UPDATE context_events SET title=?,scheduled_date=?,starts_at=?,people_json=?,
                                  revision=revision+1,reminder_generation=? WHERE user_id=? AND id=? AND revision=?''',
                               (draft.title,draft.scheduled_date.isoformat(),start.isoformat() if start else None,
                                json.dumps(draft.people),generation,user,context_id,revision))
            if changed_time:
                connection.execute("UPDATE inapp_notices SET status='invalidated' WHERE user_id=? AND context_id=? AND status='pending'",(user,context_id))
            return self._schedule(connection,user,context_id)

        canonical = {'context_id':context_id,'expected_revision':revision,**draft.model_dump(mode='json')}
        return self.engine._write(principal,'update_schedule',request_id,canonical,ContextEvent,update)

    @_validated
    def cancel_schedule(self, principal, context_id, expected_revision, request_id):
        user = Principal.model_validate(principal).user_id
        context_id = _id(context_id)
        with self.engine.storage.transaction() as connection:
            self._schedule(connection,user,context_id)
        return self.engine.cancel_context(principal,context_id,expected_revision,request_id)

    @_validated
    def refresh_notices(self, principal):
        user = Principal.model_validate(principal).user_id
        now = self.engine._now()
        with self.engine.storage.transaction(write=True) as connection:
            rows = connection.execute("SELECT * FROM context_events WHERE user_id=? AND source='local_schedule' AND status='active' AND starts_at IS NOT NULL", (user,)).fetchall()
            for row in rows:
                event = _context(row)
                if event.starts_at <= now:
                    connection.execute('''INSERT OR IGNORE INTO inapp_notices
                        (user_id,id,context_id,generation,due_at,status,created_at,acknowledged_at)
                        VALUES (?,?,?,?,?,'pending',?,NULL)''',
                        (user,str(uuid4()),event.id,event.reminder_generation,event.starts_at.isoformat(),now.isoformat()))

    @_validated
    def list_notices(self, principal):
        user = Principal.model_validate(principal).user_id
        with self.engine.storage.transaction() as connection:
            rows = connection.execute('''SELECT n.* FROM inapp_notices n JOIN context_events e
                ON e.user_id=n.user_id AND e.id=n.context_id
                WHERE n.user_id=? AND n.status='pending' AND e.status='active'
                AND e.reminder_generation=n.generation AND e.source='local_schedule'
                ORDER BY n.due_at,n.id''', (user,)).fetchall()
            return [self._notice(connection,user,row) for row in rows]

    @_validated
    def acknowledge_notice(self, principal, notice_id, request_id):
        notice_id = _id(notice_id)

        def acknowledge(connection,user,now):
            row = connection.execute('SELECT * FROM inapp_notices WHERE user_id=? AND id=?',(user,notice_id)).fetchone()
            if row is None:
                raise ChamError('not_found')
            event = self._schedule(connection,user,row['context_id'])
            if event.status != 'active' or event.reminder_generation != row['generation'] or row['status']=='invalidated':
                raise ChamError('not_found')
            if row['status']=='pending':
                connection.execute("UPDATE inapp_notices SET status='acknowledged',acknowledged_at=? WHERE user_id=? AND id=? AND status='pending'",(now.isoformat(),user,notice_id))
            row = connection.execute('SELECT * FROM inapp_notices WHERE user_id=? AND id=?',(user,notice_id)).fetchone()
            return self._notice(connection,user,row)

        return self.engine._write(principal,'acknowledge_notice',request_id,{'notice_id':notice_id},InAppNotice,acknowledge)

    @classmethod
    def _notice(cls,connection,user,row):
        event = cls._schedule(connection,user,row['context_id'])
        return InAppNotice.model_validate_json(json.dumps({**dict(row),'title':event.title,'scheduled_date':event.scheduled_date.isoformat()}))

    @staticmethod
    def _schedule(connection,user,context_id):
        event = _context(_owned(connection,'context_events',user,context_id))
        if event.source != 'local_schedule':
            raise ChamError('not_found')
        return event
