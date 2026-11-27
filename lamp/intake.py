from dataclasses import dataclass

from common import ApiError, encode, fields, integer, require_show, text
from lamp.display import record_or_replay
from plan.order import PlannedCue


@dataclass(frozen=True)
class ExecutionInput:
    show: str
    lamp: str
    request_id: str
    preview_id: int
    cue: PlannedCue
    connection: str
    short: int


def validate_delivery(show, lamp, body, connection, fact):
    fields(body, ('show', 'request_id', 'preview_id', 'cue', 'short'))
    require_show(body['show'], show)
    short = integer(body['short'], 'short')
    delivered_fact = {key: body[key] for key in ('show', 'request_id', 'preview_id', 'cue')}
    if fact is None or encode(delivered_fact) != encode(fact):
        raise ApiError(409, 'unverified_delivery', 'Delivery differs from the accepted dispatch fact')
    cue = PlannedCue.from_record(fact['cue'])
    if cue.lamp != lamp:
        raise ApiError(409, 'wrong_target', 'Accepted cue belongs to another lamp')
    return ExecutionInput(show, lamp, text(fact['request_id'], 'request_id'),
                          integer(fact['preview_id'], 'preview_id', 1), cue, connection, short)


def verify_release(delivery: ExecutionInput, qualification):
    """A grouped member only flashes on a verifiable, matching release.

    ``qualification is None`` means no release check is in scope (direct in-process
    callers); the HTTP path always supplies a fetched fact or raises HTTP 503.
    """
    if qualification is None or not qualification.get('grouped'):
        return
    if qualification.get('status') != 'released' or qualification.get('released') is not True:
        raise ApiError(409, 'group_not_released', 'This group has not been released yet')
    if (qualification.get('show') != delivery.show
            or qualification.get('request_id') != delivery.request_id
            or qualification.get('preview_id') != delivery.preview_id):
        raise ApiError(409, 'release_mismatch', 'Release qualification belongs to another card')
    try:
        qualified_cue = PlannedCue.from_record(qualification['cue'])
    except (KeyError, TypeError) as exc:
        raise ApiError(503, 'release_unavailable', 'Invalid release qualification') from exc
    if qualified_cue != delivery.cue:
        raise ApiError(409, 'release_mismatch', 'Release qualification fixes another cue')


def execute_cue(store, show, lamp, body, connection, fact, qualification=None):
    delivery = validate_delivery(show, lamp, body, connection, fact)
    verify_release(delivery, qualification)
    return record_or_replay(store, delivery)
