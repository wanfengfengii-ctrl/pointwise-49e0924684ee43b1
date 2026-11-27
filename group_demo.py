"""Business demo: same-beat dual-card preparation, release and lost-answer resume.

Run from the repository root:  python3 -B group_demo.py

It imports the frozen opening proof from sample.json and drives the exact group
through RelayRehearsal, which can withhold one HTTP exchange at a chosen phase.
The script is self-checking: any deviation exits non-zero.
"""
import json
from tempfile import TemporaryDirectory

from group_scenario import RelayRehearsal
from tests.support import SHOW


def require(actual, expected):
    if actual != expected:
        raise AssertionError(f'Expected {expected!r}, received {actual!r}')


def sample_group(preview):
    return {
        'show': SHOW,
        'group_id': 'G',
        'preview_id': preview['preview_id'],
        'members': [
            {'request_id': 'U', 'cue_id': 'A', 'target': 'alpha'},
            {'request_id': 'V', 'cue_id': 'B', 'target': 'beta'},
        ],
    }


def main():
    with TemporaryDirectory(prefix='qinghe-group-demo-') as directory, \
            RelayRehearsal(directory) as env:
        preview = env.prepare()
        body = sample_group(preview)
        alpha, beta = env.relays['alpha'], env.relays['beta']
        trail = {}

        # 1) Beta is offline while accepting the group: alpha is prepared only.
        beta.hold_next('beta-prep-lost', 'before')
        status, accepted = env.post('/prepare_group', body)
        require((status, accepted),
                (200, {'group_id': 'G', 'prepared': {'alpha': True, 'beta': False}}))
        trail['1_accept_with_beta_offline'] = accepted

        # Release cannot be persisted yet.
        status, waiting_release = env.post('/release_group', {'show': SHOW, 'group_id': 'G'})
        require((status, waiting_release['status']), (200, 'pending'))
        trail['2_release_while_one_unprepared'] = waiting_release['status']

        # 2) Before release the normal /send entry and an early direct execution
        #    of a known accepted request both leave the lamps dark.
        alpha.hold_next('early-u', 'before', path='/execute')
        status, sent_u = env.send(preview, 'U', 'A')
        require((status, sent_u['status']), (200, 'pending'))
        early_status, _early_body = alpha.held['early-u'].request.forward(env.lamps['alpha'].port)
        trail['3_early_execute_http'] = early_status
        require(env.flash('alpha', 1)[0], 404)
        require(env.flash('beta', 1)[0], 404)

        # 3) Beta durably prepares but its reply is withheld; reopen on the same
        #    databases and continue with the identical request.
        beta.hold_next('beta-prep-reply-lost', 'after')
        status, held_prep = env.post('/prepare_group', body)
        require(held_prep['prepared'], {'alpha': True, 'beta': False})
        require(beta.held['beta-prep-reply-lost'].result[0], 200)
        trail['4_beta_prepare_reply_lost'] = held_prep['prepared']

        env.restart()
        status, prepared = env.post('/prepare_group', body)
        require((status, prepared),
                (200, {'group_id': 'G', 'prepared': {'alpha': True, 'beta': True}}))
        trail['5_both_prepared_after_reopen'] = prepared
        require(env.get('/lookup', request_id='U')[1]['status'], 'pending')
        require(env.get('/lookup', request_id='V')[1]['status'], 'pending')

        # Rejected same-group-different-parameters and occupied original numbers
        # leave the fixed group intact for the original continuation.
        changed = dict(body, members=[body['members'][0],
                                      {'request_id': 'X', 'cue_id': 'B', 'target': 'beta'}])
        changed_status, _ = env.post('/prepare_group', changed)
        occupied_status, _ = env.post('/prepare_group',
                                      dict(body, group_id='G2',
                                           members=[body['members'][0],
                                                    {'request_id': 'Z', 'cue_id': 'B',
                                                     'target': 'beta'}]))
        require((changed_status, occupied_status), (409, 409))
        trail['6_conflicts_rejected'] = {'same_group_changed': changed_status,
                                         'request_occupied': occupied_status}

        # 4) Explicit release.  Alpha really flashes #1 but its reply is lost;
        #    beta's execution is deferred before it reaches the lamp.
        alpha.hold_next('alpha-light-reply-lost', 'after', path='/execute')
        beta.hold_next('beta-exec-deferred', 'before', path='/execute')
        status, released = env.post('/release_group', {'show': SHOW, 'group_id': 'G'})
        require((status, released['status']), (200, 'released'))
        trail['7_released_but_replies_outstanding'] = {
            rid: order['status'] for rid, order in released['orders'].items()}
        require(env.flash('alpha', 1)[1]['request_id'], 'U')
        require(env.flash('alpha', 2)[0], 404)
        require(env.flash('beta', 1)[0], 404)
        status, incomplete_book = env.close_book()
        require((status, incomplete_book['status']), (200, 'pending'))
        trail['8_close_before_both_verified'] = incomplete_book

        # 5) Reopen after the lost answer and continue through the same release
        #    entry.  Alpha reclaims its original lamp number instead of adding #2;
        #    beta performs its first flash, also #1 on its own station.
        env.restart()
        status, resumed = env.post('/release_group', {'show': SHOW, 'group_id': 'G'})
        require((status, resumed['status']), (200, 'released'))
        numbers = {rid: (order['status'], order.get('actual_lamp'), order.get('flash_number'))
                   for rid, order in resumed['orders'].items()}
        require(numbers, {'U': ('lit', 'alpha', 1), 'V': ('lit', 'beta', 1)})
        require(env.flash('alpha', 1)[1]['request_id'], 'U')
        require(env.flash('alpha', 2)[0], 404)
        require(env.flash('beta', 1)[1]['request_id'], 'V')
        require(env.flash('beta', 2)[0], 404)
        trail['9_resumed_original_numbers'] = numbers

        # 6) Both original orders are verified against the real flashes, so the
        #    leader can seal the book and reread the fixed pages by book id.
        status, book = env.close_book()
        require((status, book['status']), (200, 'closed'))
        archived = [[row['request_id'], row['lamp'], row['number'],
                     row['cue']['source']['cue_id'], row['cue']['text']]
                    for row in book['entries']]
        require(archived, [['U', 'alpha', 1, 'A', '吸气'], ['V', 'beta', 1, 'B', '收声']])
        status, reread = env.get('/read_book', book_id=book['book_id'])
        require((status, reread), (200, book))
        trail['10_closed_book'] = {
            'book_id': book['book_id'],
            'entries': archived,
            'reread_by_book_id': True,
        }

        print('GROUP_RELEASE_DEMO ' + json.dumps(trail, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
