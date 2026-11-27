from dataclasses import asdict

from common import ApiError, encode, fields, integer, require_show, text
from plan.order import PlannedCue


def accept_preparation(store, show, lamp, body):
    """Durably accept (or identically re-confirm) a group's designated card.

    Preparation never records a flash.  Repeated preparation with the same
    content is idempotent so a held reply can be recovered after reopening.
    """
    fields(body, ('show', 'group_id', 'request_id', 'preview_id', 'cue'))
    require_show(body['show'], show)
    group_id = text(body['group_id'], 'group_id')
    request_id = text(body['request_id'], 'request_id')
    preview_id = integer(body['preview_id'], 'preview_id', 1)
    if not isinstance(body['cue'], dict):
        raise ApiError(400, 'invalid_cue', 'cue must be the fixed planned cue object')
    cue = PlannedCue.from_record(body['cue'])
    if cue.lamp != lamp:
        raise ApiError(409, 'wrong_target', 'Prepared cue belongs to another lamp')

    with store.transaction() as db:
        previous = store.load_prepared_card(show, lamp, request_id, db)
        if previous is not None:
            same = (previous['group_id'] == group_id and previous['preview_id'] == preview_id
                    and encode(previous['cue']) == encode(body['cue']))
            if not same:
                raise ApiError(409, 'prepared_conflict',
                               'This request already prepares different parameters')
        else:
            store.commit_prepared_card(db, show, lamp, request_id, group_id, preview_id, asdict(cue))
    return {'prepared': True, 'group_id': group_id, 'request_id': request_id}
