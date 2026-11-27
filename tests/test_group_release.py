"""Joint verification for same-beat dual-card preparation and release.

These cases follow the worked narrative in GROUP_RELEASE.md: one station stays
unprepared, every pre-release lighting channel is blocked, both stations become
durably prepared across a reopen, explicit release lights both cards once, and a
lost reply followed by reopen reclaims the original lamp number.
"""
import unittest
from tempfile import TemporaryDirectory

from group_scenario import RelayRehearsal
from tests.support import SHOW


def group_body(preview, group_id='G', first='U', second='V'):
    return {
        'show': SHOW,
        'group_id': group_id,
        'preview_id': preview['preview_id'],
        'members': [
            {'request_id': first, 'cue_id': 'A', 'target': 'alpha'},
            {'request_id': second, 'cue_id': 'B', 'target': 'beta'},
        ],
    }


class GroupReleaseTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory(prefix='qinghe-group-test-'))
        self.env = self.enterContext(RelayRehearsal(directory))
        self.preview = self.env.prepare()
        self.body = group_body(self.preview)

    def prepare(self, body=None):
        return self.env.post('/prepare_group', body or self.body)

    def release(self, group_id='G'):
        return self.env.post('/release_group', {'show': SHOW, 'group_id': group_id})

    def test_one_station_missing_then_reopen_verifies_both(self):
        beta = self.env.relays['beta']
        beta.hold_next('beta-prepare-lost', 'before')
        status, accepted = self.prepare()
        self.assertEqual(status, 200)
        self.assertEqual(accepted, {'group_id': 'G',
                                    'prepared': {'alpha': True, 'beta': False}})

        # Both original numbers are accepted and queryable, still pending.
        self.assertEqual(self.env.get('/lookup', request_id='U')[1]['status'], 'pending')
        self.assertEqual(self.env.get('/lookup', request_id='V')[1]['status'], 'pending')
        self.assertEqual(self.release()[1]['status'], 'pending')

        # Beta now commits preparation but the reply is withheld.
        beta.hold_next('beta-prepare-held', 'after')
        status, held = self.prepare()
        self.assertEqual((status, held['prepared']), (200, {'alpha': True, 'beta': False}))
        self.assertEqual(beta.held['beta-prepare-held'].result[0], 200)

        # Reopen on the original databases and continue with the same parameters.
        self.env.restart()
        status, ready = self.prepare()
        self.assertEqual((status, ready), (200, {'group_id': 'G',
                                                 'prepared': {'alpha': True, 'beta': True}}))
        # Preparation itself never produced a light.
        self.assertEqual(self.env.flash('alpha', 1)[0], 404)
        self.assertEqual(self.env.flash('beta', 1)[0], 404)
        # Orders stay pending until the officer explicitly releases.
        self.assertEqual(self.env.get('/lookup', request_id='U')[1]['status'], 'pending')
        self.assertEqual(self.env.get('/lookup', request_id='V')[1]['status'], 'pending')

    def test_prerelease_send_early_execute_and_retry_cannot_light(self):
        status, ready = self.prepare()
        self.assertEqual(ready['prepared'], {'alpha': True, 'beta': True})

        # Capture a known accepted execution request through the normal entry.
        self.env.relays['alpha'].hold_next('early-u', 'before', path='/execute')
        status, sent = self.env.send(self.preview, 'U', 'A')
        self.assertEqual((status, sent['status']), (200, 'pending'))
        early = self.env.relays['alpha'].held['early-u'].request
        forwarded = early.forward(self.env.lamps['alpha'].port)
        self.assertNotEqual(forwarded[0], 200)

        # Ordinary retry/redelivery before release also stays dark.
        status, retried = self.env.send(self.preview, 'U', 'A')
        self.assertEqual(retried['status'], 'pending')
        self.env.relays['beta'].hold_next('early-v', 'before', path='/execute')
        self.assertEqual(self.env.send(self.preview, 'V', 'B')[1]['status'], 'pending')
        self.env.relays['beta'].held['early-v'].request.forward(self.env.lamps['beta'].port)

        self.assertEqual(self.env.flash('alpha', 1)[0], 404)
        self.assertEqual(self.env.flash('beta', 1)[0], 404)

        # An ungrouped card keeps its original single-card behaviour.
        status, card_c = self.env.send(self.preview, 'C', 'C')
        self.assertEqual((status, card_c['status'], card_c['flash_number']), (200, 'lit', 1))
        self.assertEqual(self.env.flash('alpha', 1)[1]['request_id'], 'C')

    def test_release_lights_both_once_and_lost_reply_reopen_reclaims_number(self):
        self.assertEqual(self.prepare()[1]['prepared'], {'alpha': True, 'beta': True})

        # Alpha commits its first light but loses the reply; beta is deferred.
        self.env.relays['alpha'].hold_next('alpha-light-held', 'after', path='/execute')
        self.env.relays['beta'].hold_next('beta-exec-deferred', 'before', path='/execute')
        status, released = self.release()
        self.assertEqual(status, 200)
        self.assertEqual(released['status'], 'released')
        self.assertEqual({rid: order['status'] for rid, order in released['orders'].items()},
                         {'U': 'pending', 'V': 'pending'})

        # The actual alpha flash exists and is unique; beta is still dark.
        self.assertEqual(self.env.flash('alpha', 1)[1]['request_id'], 'U')
        self.assertEqual(self.env.flash('alpha', 2)[0], 404)
        self.assertEqual(self.env.flash('beta', 1)[0], 404)
        status, closing = self.env.close_book()
        self.assertEqual(status, 200)
        self.assertEqual(closing['status'], 'pending')
        self.assertIn('V', closing['pending'])

        # Reopen after the lost answer and continue through the release entry.
        self.env.restart()
        status, done = self.release()
        self.assertEqual((status, done['status']), (200, 'released'))
        self.assertEqual((done['orders']['U']['status'], done['orders']['U']['flash_number']),
                         ('lit', 1))
        self.assertEqual((done['orders']['V']['status'], done['orders']['V']['flash_number']),
                         ('lit', 1))

        # The retry reclaims the original lamp numbers instead of adding flashes.
        self.assertEqual(self.env.flash('alpha', 1)[1]['request_id'], 'U')
        self.assertEqual(self.env.flash('alpha', 2)[0], 404)
        self.assertEqual(self.env.flash('beta', 1)[1]['request_id'], 'V')
        self.assertEqual(self.env.flash('beta', 2)[0], 404)
        self.assertEqual(self.env.get('/lookup', request_id='U'), (200, done['orders']['U']))

        status, book = self.env.close_book()
        self.assertEqual((status, book['status']), (200, 'closed'))
        rows = [(entry['request_id'], entry['lamp'], entry['number']) for entry in book['entries']]
        self.assertEqual(rows, [('U', 'alpha', 1), ('V', 'beta', 1)])
        self.assertEqual(self.env.get('/read_book', book_id=book['book_id']), (200, book))

        # Continuing the released group stays idempotent after the book is sealed.
        status, again = self.release()
        self.assertEqual(again['orders']['U']['flash_number'], 1)
        self.assertEqual(again['orders']['V']['flash_number'], 1)
        self.assertEqual(self.env.flash('alpha', 2)[0], 404)
        self.assertEqual(self.env.flash('beta', 2)[0], 404)

        # The sealed pages stay fixed and rereadable by book id after a reopen.
        self.env.restart()
        self.assertEqual(self.env.get('/read_book', book_id=book['book_id']), (200, book))

    def test_release_works_directly_after_reopen_from_durable_preparation(self):
        self.assertEqual(self.prepare()[1]['prepared'], {'alpha': True, 'beta': True})
        self.env.restart()
        status, released = self.release()
        self.assertEqual((status, released['status']), (200, 'released'))
        self.assertEqual((released['orders']['U']['status'], released['orders']['U']['flash_number']),
                         ('lit', 1))
        self.assertEqual((released['orders']['V']['status'], released['orders']['V']['flash_number']),
                         ('lit', 1))

    def test_conflicts_reject_atomically_and_order_free_continuation(self):
        self.assertEqual(self.prepare()[0], 200)

        # Same group id, same valid pair shape, but one original number changed.
        changed = group_body(self.preview, second='X')
        status, conflict = self.env.post('/prepare_group', changed)
        self.assertEqual(status, 409)
        self.assertEqual(self.prepare()[1]['prepared'], {'alpha': True, 'beta': True})

        # A different frozen proof under the same group id also conflicts.
        status, second_preview = self.env.post('/preview', {
            'show': SHOW, 'revision': self.preview['revision'],
            'section': '开场', 'assignments': {'高声部': 'alpha', '低声部': 'beta'}})
        self.assertEqual(status, 201)
        other_preview_body = dict(self.body, preview_id=second_preview['preview_id'])
        self.assertEqual(self.env.post('/prepare_group', other_preview_body)[0], 409)

        # A fresh group reusing U is refused and leaves no half group/order.
        occupied = group_body(self.preview, group_id='G2', first='U', second='Z')
        self.assertEqual(self.env.post('/prepare_group', occupied)[0], 409)
        self.assertEqual(self.env.get('/lookup', request_id='Z')[0], 404)
        self.assertEqual(self.release('G2')[0], 404)

        # An ordinary order also owns its original number.
        self.assertEqual(self.env.send(self.preview, 'W', 'C')[1]['status'], 'lit')
        ordinary = group_body(self.preview, group_id='G3', first='W', second='Q')
        self.assertEqual(self.env.post('/prepare_group', ordinary)[0], 409)
        self.assertEqual(self.env.get('/lookup', request_id='Q')[0], 404)

        # Re-delivery with swapped array order is the same fixed group.
        swapped = dict(self.body)
        swapped['members'] = list(reversed(self.body['members']))
        status, repeated = self.env.post('/prepare_group', swapped)
        self.assertEqual((status, repeated['group_id']), (200, 'G'))

    def test_pair_rules_and_unknown_references(self):
        # Target must match the frozen proof.
        wrong_target = group_body(self.preview)
        wrong_target['members'][0]['target'] = 'beta'
        self.assertEqual(self.env.post('/prepare_group', wrong_target)[0], 409)

        # A/C do not share the same beat (C is frozen onto alpha too).
        off_beat = {
            'show': SHOW, 'group_id': 'GB', 'preview_id': self.preview['preview_id'],
            'members': [
                {'request_id': 'U', 'cue_id': 'A', 'target': 'alpha'},
                {'request_id': 'V', 'cue_id': 'C', 'target': 'alpha'},
            ],
        }
        self.assertEqual(self.env.post('/prepare_group', off_beat)[0], 409)

        # Repeated original numbers are rejected.
        self.assertEqual(self.prepare(group_body(self.preview, first='U', second='U'))[0], 409)

        bad_size = dict(self.body, members=self.body['members'][:1])
        self.assertEqual(self.env.post('/prepare_group', bad_size)[0], 400)

        unknown_cue = {
            'show': SHOW, 'group_id': 'GC', 'preview_id': self.preview['preview_id'],
            'members': [
                {'request_id': 'U1', 'cue_id': 'A', 'target': 'alpha'},
                {'request_id': 'V1', 'cue_id': 'ZZ', 'target': 'beta'},
            ],
        }
        self.assertEqual(self.env.post('/prepare_group', unknown_cue)[0], 404)
        unknown_preview = dict(self.body, group_id='GD', preview_id=99)
        self.assertEqual(self.env.post('/prepare_group', unknown_preview)[0], 404)
        self.assertEqual(self.env.post('/release_group', {'show': SHOW, 'group_id': 'NOPE'})[0], 404)
        self.assertEqual(self.env.post('/release_group', {'show': 'other', 'group_id': 'G'})[0], 404)


if __name__ == '__main__':
    unittest.main()
