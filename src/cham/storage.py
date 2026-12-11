import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .models import ChamError

SCHEMA = (
    '''CREATE TABLE memories (
        user_id TEXT NOT NULL, id TEXT NOT NULL, action TEXT NOT NULL,
        trigger_json TEXT NOT NULL, prep_items_json TEXT NOT NULL,
        deadline TEXT, confirmation_state TEXT NOT NULL CHECK(confirmation_state='confirmed'),
        status TEXT NOT NULL CHECK(status IN ('pending','completed','canceled')),
        revision INTEGER NOT NULL CHECK(revision>=1), completed_at TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY(user_id,id))''',
    '''CREATE TABLE context_events (
        user_id TEXT NOT NULL, id TEXT NOT NULL, event_type TEXT NOT NULL,
        people_json TEXT NOT NULL, starts_at TEXT, ends_at TEXT, observed_at TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('active','canceled')),
        revision INTEGER NOT NULL CHECK(revision>=1), PRIMARY KEY(user_id,id))''',
    '''CREATE TABLE memory_history (
        user_id TEXT NOT NULL, memory_id TEXT NOT NULL, revision INTEGER NOT NULL,
        previous_status TEXT, next_status TEXT NOT NULL, reason TEXT NOT NULL, changed_at TEXT NOT NULL,
        PRIMARY KEY(user_id,memory_id,revision),
        FOREIGN KEY(user_id,memory_id) REFERENCES memories(user_id,id))''',
    '''CREATE TABLE request_results (
        user_id TEXT NOT NULL, operation TEXT NOT NULL, request_id TEXT NOT NULL,
        canonical_payload_hash TEXT NOT NULL, result_json TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(user_id,operation,request_id))''',
)

SCHEDULE_MIGRATION = (
    "ALTER TABLE context_events ADD COLUMN source TEXT NOT NULL DEFAULT 'sample'",
    'ALTER TABLE context_events ADD COLUMN title TEXT',
    'ALTER TABLE context_events ADD COLUMN scheduled_date TEXT',
    "ALTER TABLE context_events ADD COLUMN timezone TEXT NOT NULL DEFAULT 'Asia/Seoul'",
    'ALTER TABLE context_events ADD COLUMN reminder_generation INTEGER NOT NULL DEFAULT 1 CHECK(reminder_generation>=1)',
    '''CREATE TABLE inapp_notices (
        user_id TEXT NOT NULL, id TEXT NOT NULL, context_id TEXT NOT NULL,
        generation INTEGER NOT NULL, due_at TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending','acknowledged','invalidated')),
        created_at TEXT NOT NULL, acknowledged_at TEXT,
        PRIMARY KEY(user_id,id), UNIQUE(user_id,context_id,generation),
        FOREIGN KEY(user_id,context_id) REFERENCES context_events(user_id,id))''',
)

LEGACY_COLUMNS = {
    'memories': 'user_id id action trigger_json prep_items_json deadline confirmation_state status revision completed_at created_at updated_at'.split(),
    'context_events': 'user_id id event_type people_json starts_at ends_at observed_at status revision'.split(),
    'memory_history': 'user_id memory_id revision previous_status next_status reason changed_at'.split(),
    'request_results': 'user_id operation request_id canonical_payload_hash result_json created_at'.split(),
}


class Storage:
    def __init__(self, db_path: Path, *, allow_migration=False):
        self.path = Path(db_path)
        if str(self.path) == ':memory:':
            raise ChamError('file_database_required')
        with self.transaction(write=True) as connection:
            version = connection.execute('PRAGMA user_version').fetchone()[0]
            tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            has_objects = connection.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone() is not None
            if version == 0 and not has_objects:
                for statement in SCHEMA:
                    connection.execute(statement)
                version = 1
                allow_migration = True  # A newly created empty database has no user records.
                tables = set(LEGACY_COLUMNS)
            if version == 1 and tables == set(LEGACY_COLUMNS):
                for table, columns in LEGACY_COLUMNS.items():
                    actual = [row['name'] for row in connection.execute(f'PRAGMA table_info({table})')]
                    if actual != columns:
                        raise ChamError('unsupported_schema')
                if not allow_migration:
                    raise ChamError('schema_migration_required')
                for statement in SCHEDULE_MIGRATION:
                    connection.execute(statement)
                connection.execute('PRAGMA user_version=2')
            elif version != 2 or tables != set(LEGACY_COLUMNS) | {'inapp_notices'}:
                raise ChamError('unsupported_schema')
            self._validate_schema(connection)

    @staticmethod
    def _validate_schema(connection):
        columns = {**LEGACY_COLUMNS,
                   'context_events': LEGACY_COLUMNS['context_events'] + ['source','title','scheduled_date','timezone','reminder_generation'],
                   'inapp_notices': 'user_id id context_id generation due_at status created_at acknowledged_at'.split()}
        keys = {'memories':['user_id','id'],'context_events':['user_id','id'],
                'memory_history':['user_id','memory_id','revision'],
                'request_results':['user_id','operation','request_id'],'inapp_notices':['user_id','id']}
        for table, expected in columns.items():
            info = list(connection.execute(f'PRAGMA table_info({table})'))
            primary = [row['name'] for row in sorted(info,key=lambda row:row['pk']) if row['pk']]
            if [row['name'] for row in info] != expected or primary != keys[table]:
                raise ChamError('unsupported_schema')
        unique_keys = []
        for index in connection.execute('PRAGMA index_list(inapp_notices)').fetchall():
            if index['unique']:
                name = index['name'].replace('"','""')
                unique_keys.append([row['name'] for row in connection.execute(f'PRAGMA index_info("{name}")')])
        foreign = connection.execute('PRAGMA foreign_key_list(inapp_notices)').fetchall()
        groups = {}
        for row in foreign:
            if row['table']=='context_events':
                groups.setdefault(row['id'],set()).add((row['from'],row['to']))
        if ['user_id','context_id','generation'] not in unique_keys or {('user_id','user_id'),('context_id','id')} not in groups.values():
            raise ChamError('unsupported_schema')

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=2, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def transaction(self, *, write=False):
        try:
            with self.connect() as connection:
                connection.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                try:
                    yield connection
                    connection.commit()
                except BaseException:
                    connection.rollback()
                    raise
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise ChamError('storage_busy') from None
            raise ChamError('storage_error') from None
        except sqlite3.DatabaseError:
            raise ChamError('storage_error') from None
