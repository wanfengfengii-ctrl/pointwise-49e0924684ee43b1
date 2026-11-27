import json
from dataclasses import asdict, dataclass

from common import ApiError, database, encode


GROUP_ACCEPTED = 'accepted'
GROUP_RELEASED = 'released'


@dataclass(frozen=True)
class GroupMember:
    request_id: str
    cue_id: str
    target: str
    position: int
    prepared: bool


@dataclass(frozen=True)
class GroupRecord:
    show: str
    group_id: str
    preview_id: int
    status: str
    members: tuple[GroupMember, ...]

    @property
    def released(self):
        return self.status == GROUP_RELEASED

    @property
    def all_prepared(self):
        return all(member.prepared for member in self.members)

    def by_request(self):
        return {member.request_id: member for member in self.members}


class GroupStore:
    """Persistent fixed proof groups and their verified preparation state."""

    def __init__(self, path):
        self.path = path

    def initialize(self):
        with database(self.path) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS release_groups (
                    show TEXT NOT NULL, group_id TEXT NOT NULL,
                    preview_id INTEGER NOT NULL, status TEXT NOT NULL
                        CHECK (status IN ('accepted', 'released')),
                    PRIMARY KEY (show, group_id)
                );
                CREATE TABLE IF NOT EXISTS group_members (
                    show TEXT NOT NULL, group_id TEXT NOT NULL,
                    position INTEGER NOT NULL, request_id TEXT NOT NULL,
                    cue_id TEXT NOT NULL, target TEXT NOT NULL,
                    prepared INTEGER NOT NULL DEFAULT 0 CHECK (prepared IN (0, 1)),
                    PRIMARY KEY (show, group_id, request_id),
                    UNIQUE (show, request_id)
                );
            ''')

    @staticmethod
    def _member(row):
        return GroupMember(row['request_id'], row['cue_id'], row['target'],
                           row['position'], bool(row['prepared']))

    def _load(self, db, show, group_id):
        group = db.execute('SELECT * FROM release_groups WHERE show = ? AND group_id = ?',
                           (show, group_id)).fetchone()
        if group is None:
            return None
        rows = db.execute('SELECT * FROM group_members WHERE show = ? AND group_id = ? '
                         'ORDER BY position', (show, group_id)).fetchall()
        return GroupRecord(show, group_id, group['preview_id'], group['status'],
                           tuple(self._member(row) for row in rows))

    def get_group(self, show, group_id):
        with database(self.path) as db:
            return self._load(db, show, group_id)

    def accept_group(self, show, group_id, preview_id, resolved):
        """Accept a fixed pair atomically.

        ``resolved`` is a sequence of ``(request_id, PlannedCue)`` in the caller's
        order.  Re-delivery is compared by request id, so array order may change.
        """
        with database(self.path, write=True) as db:
            existing = self._load(db, show, group_id)
            if existing is not None:
                incoming = {request_id: cue for request_id, cue in resolved}
                stored = existing.by_request()
                same_members = (set(incoming) == set(stored)
                                and existing.preview_id == preview_id
                                and all(stored[request_id].cue_id == cue.source.cue_id
                                        and stored[request_id].target == cue.lamp
                                        for request_id, cue in resolved))
                if not same_members:
                    raise ApiError(409, 'group_conflict',
                                   'This group id already fixes different parameters')
                return existing

            # Every original request number is claimed at first acceptance, so a
            # rejection here must leave neither the group nor half of its orders.
            for request_id, _cue in resolved:
                row = db.execute('SELECT group_id FROM orders WHERE show = ? AND request_id = ?',
                                 (show, request_id)).fetchone()
                if row is None:
                    continue
                if row['group_id'] is None:
                    raise ApiError(409, 'request_conflict',
                                   f'Request {request_id} is already used by an ordinary order')
                raise ApiError(409, 'request_conflict',
                               f'Request {request_id} already belongs to another group')

            db.execute('INSERT INTO release_groups(show, group_id, preview_id, status) '
                       'VALUES (?, ?, ?, ?)',
                       (show, group_id, preview_id, GROUP_ACCEPTED))
            members = []
            for position, (request_id, cue) in enumerate(resolved):
                db.execute('INSERT INTO orders(show, request_id, preview_id, cue, group_id) '
                           'VALUES (?, ?, ?, ?, ?)',
                           (show, request_id, preview_id, encode(asdict(cue)), group_id))
                db.execute('INSERT INTO group_members(show, group_id, position, request_id, '
                           'cue_id, target, prepared) VALUES (?, ?, ?, ?, ?, ?, 0)',
                           (show, group_id, position, request_id, cue.source.cue_id, cue.lamp))
                members.append(GroupMember(request_id, cue.source.cue_id, cue.lamp, position, False))
            return GroupRecord(show, group_id, preview_id, GROUP_ACCEPTED, tuple(members))

    def mark_prepared(self, show, group_id, request_id):
        with database(self.path, write=True) as db:
            db.execute('UPDATE group_members SET prepared = 1 '
                       'WHERE show = ? AND group_id = ? AND request_id = ?',
                       (show, group_id, request_id))
            return self._load(db, show, group_id)

    def mark_released(self, show, group_id):
        with database(self.path, write=True) as db:
            db.execute("UPDATE release_groups SET status = 'released' "
                       'WHERE show = ? AND group_id = ? AND status != ?',
                       (show, group_id, GROUP_RELEASED))
            return self._load(db, show, group_id)

    def qualification(self, show, request_id):
        """Verifiable release fact consumed by the lamps before a first flash."""
        with database(self.path) as db:
            row = db.execute('SELECT preview_id, cue, group_id FROM orders '
                             'WHERE show = ? AND request_id = ?',
                             (show, request_id)).fetchone()
            if row is None:
                return None
            if row['group_id'] is None:
                return {'show': show, 'request_id': request_id, 'grouped': False}
            group = db.execute('SELECT status FROM release_groups WHERE show = ? AND group_id = ?',
                               (show, row['group_id'])).fetchone()
            if group is None:
                return None
            return {
                'show': show,
                'request_id': request_id,
                'grouped': True,
                'group_id': row['group_id'],
                'status': group['status'],
                'released': group['status'] == GROUP_RELEASED,
                'preview_id': row['preview_id'],
                'cue': json.loads(row['cue']),
            }
