import json
import unittest

from review_lab import DeskGate
from tests.support import ClassroomTest


class ReviewedSubmissionTests(ClassroomTest):
    """Business regression for the reviewed hand-in mode (see REVIEWED-ANSWERS.md)."""

    def setUp(self):
        super().setUp()
        DeskGate.install(self.link.server)

    def start_reviewed(self):
        response = self.web_post('/start', {'version_id': self.sample, 'mode': 'reviewed'},
                                 form=True)
        self.assertEqual(response.status, 201, response.text)
        self.assertEqual(self.attribute(response, 'mode'), 'reviewed')
        return self.attribute(response, 'attempt')

    def preview(self, attempt_id, fold_id='A'):
        return self.web_post('/answer/preview', {'attempt_id': attempt_id, 'fold_id': fold_id})

    def confirm(self, attempt_id, preview_id, submission_id):
        return self.web_post('/answer', {'attempt_id': attempt_id, 'preview_id': preview_id,
                                        'submission_id': submission_id})

    def withdraw(self, attempt_id, submission_id):
        return self.web_post('/answer/withdraw', {'attempt_id': attempt_id,
                                                 'submission_id': submission_id})

    def status(self, attempt_id, submission_id):
        return self.web_get(f'/answer/status?attempt_id={attempt_id}&submission_id={submission_id}',
                            as_json=True)

    def test_01_preview_confirm_freezes_reviewed_entries(self):
        attempt = self.start_reviewed()
        self.arm_card(attempt, 'paper')
        grant = self.clue(attempt, 'diagonal', 'w1')
        self.assertEqual(grant.status, 200)
        preview = self.preview(attempt, 'A')
        self.assertEqual(preview.status, 200, preview.text)
        self.assertEqual(preview.data['fold_id'], 'A')
        self.assertEqual([(entry['source'], entry['event'], entry['clue_id'])
                          for entry in preview.data['entries']], [('web', 'clue', 'diagonal')])
        # desk reveals yi after preview, before confirm -> confirm must send back to review
        self.assertEqual(self.action('paper', 'desk-yi', face='yi').status, 200)
        stale = self.confirm(attempt, preview.data['preview_id'], 'sub-1')
        self.assertEqual((stale.status, stale.data['error']), (409, 'review_required'))
        self.assertEqual(self.report(attempt_id=attempt).status, 404)
        # fresh preview now carries the desk fact, and confirming signs a frozen report
        refreshed = self.preview(attempt, 'A')
        self.assertEqual(refreshed.status, 200)
        self.assertEqual([(entry['source'], entry['event'], entry['face'])
                          for entry in refreshed.data['entries']],
                         [('web', 'clue', None), ('desk', 'revealed', 'yi')])
        confirmed = self.confirm(attempt, refreshed.data['preview_id'], 'sub-2')
        self.assertEqual((confirmed.status, confirmed.data['state']), (200, 'confirmed'), confirmed.text)
        self.assertIn('answer_id', confirmed.data)
        self.assertIn('report_id', confirmed.data)
        report = self.report(attempt_id=attempt).data
        self.assertEqual(report['judgment'], {'fold_id': 'A', 'correct': True})
        self.assertEqual(report['card_state'], 'revealed')
        self.assertEqual([(entry['source'], entry['event'], entry['reference'])
                          for entry in report['entries']],
                         [('web', 'clue', self.attribute(grant, 'receipt')),
                          ('desk', 'revealed', 'desk-yi')])
        self.assertEqual([entry['body'] for entry in report['entries']],
                         ['先沿对角线折', '右角向内折'])
        # confirm is idempotent and re-reading by report id matches the snapshot
        again = self.confirm(attempt, refreshed.data['preview_id'], 'sub-2')
        self.assertEqual(again.data, confirmed.data)
        self.assertEqual(self.report(report_id=confirmed.data['report_id']).data, report)

    def test_02_pending_submission_pauses_new_grants_but_resumes(self):
        attempt = self.start_reviewed()
        self.arm_card(attempt, 'paper')
        preview = self.preview(attempt, 'A')
        self.stop_desk()
        pending = self.confirm(attempt, preview.data['preview_id'], 'sub-1')
        self.assertEqual((pending.status, pending.data['state']), (202, 'pending'))
        # new web clue requests pause while a submission is pending ...
        paused = self.clue(attempt, 'left', 'w2')
        self.assertEqual((paused.status, self.attribute(paused, 'state')), (202, 'pending'))
        self.assertEqual(self.receipts(attempt), ())
        # ... while the already-granted receipt can still be replayed (none here) and
        # the pending submission can be looked up by id
        lookup = self.status(attempt, 'sub-1')
        self.assertEqual((lookup.status, lookup.data['state']), (202, 'pending'))
        self.assertEqual(lookup.data['preview_id'], preview.data['preview_id'])
        # desk back: original parameters resume the same submission to a terminal verdict
        self.open_desk()
        resumed = self.confirm(attempt, preview.data['preview_id'], 'sub-1')
        self.assertEqual((resumed.status, resumed.data['state']), (200, 'confirmed'))
        self.assertEqual(self.report(attempt_id=attempt).status, 200)

    def test_03_lost_answer_reply_then_withdraw_wins(self):
        attempt = self.start_reviewed()
        self.arm_card(attempt, 'paper')
        preview = self.preview(attempt, 'A')
        lost = DeskGate.arm(self.link.server, 'POST', '/review-lock',
                            fields={'submission_id': 'sub-1'}, drop_reply=True)
        first = self.confirm(attempt, preview.data['preview_id'], 'sub-1')
        self.assertEqual((first.status, first.data['state']), (202, 'pending'))
        self.assertTrue(lost.forwarded.is_set())
        self.assertEqual(lost.result.status, 200)
        # withdrawal wins the single terminal verdict and releases the card lock
        withdrawn = self.withdraw(attempt, 'sub-1')
        self.assertEqual((withdrawn.status, withdrawn.data['state']), (200, 'withdrawn'))
        # a late confirmation can only recover the withdrawn verdict; nothing is sealed
        late = self.confirm(attempt, preview.data['preview_id'], 'sub-1')
        self.assertEqual((late.status, late.data['state']), (200, 'withdrawn'))
        self.assertEqual(self.report(attempt_id=attempt).status, 404)
        # the unopened original card can still take its first reveal, then practice continues
        reveal = self.action('paper', 'late-first', face='yi')
        self.assertEqual(reveal.status, 200, reveal.text)
        self.assertEqual(reveal.data['origin_action_id'], 'late-first')
        self.assertEqual(self.clue(attempt, 'right', 'w2').status, 200)
        # a fresh reviewed submission may now sign the continued practice
        continued = self.preview(attempt, 'A')
        self.assertEqual(continued.status, 200)
        signed = self.confirm(attempt, continued.data['preview_id'], 'sub-2')
        self.assertEqual((signed.status, signed.data['state']), (200, 'confirmed'))
        report = self.report(attempt_id=attempt).data
        self.assertEqual(report['card_state'], 'revealed')
        self.assertEqual([entry['event'] for entry in report['entries']][-1], 'revealed')
        print('核对交件·撤回：失答待定=' + first.data['state'] + '，撤回终局='
              + withdrawn.data['state'] + '，迟到确认=' + late.data['state']
              + '，原卡首揭动作=' + reveal.data['origin_action_id']
              + '，续办交件=' + signed.data['state'])

    def test_04_confirm_wins_blocks_late_first_reveal(self):
        attempt = self.start_reviewed()
        self.arm_card(attempt, 'paper')
        self.clue(attempt, 'diagonal', 'w1')
        preview = self.preview(attempt, 'A')
        alternative = self.preview(attempt, 'B')
        confirmed = self.confirm(attempt, preview.data['preview_id'], 'sub-1')
        self.assertEqual((confirmed.status, confirmed.data['state']), (200, 'confirmed'))
        blocked = self.action('paper', 'late', face='yi')
        self.assertEqual((blocked.status, blocked.data['error']), (409, 'review_locked'))
        # withdraw after confirmation is refused, but the signed result stays readable
        refused = self.withdraw(attempt, 'sub-1')
        self.assertEqual((refused.status, refused.data['state']), (409, 'confirmed'))
        self.assertEqual(refused.data['report_id'], confirmed.data['report_id'])
        self.assertEqual(self.report(report_id=confirmed.data['report_id']).status, 200)
        # a different preview cannot reuse the bound submission id
        conflict = self.confirm(attempt, alternative.data['preview_id'], 'sub-1')
        self.assertEqual((conflict.status, conflict.data['error']), (409, 'submission_conflict'))
        print('核对交件·确认：迟到首揭=' + str(blocked.status) + '，撤回='
              + str(refused.status) + '，同号改参=' + str(conflict.status))

    def test_05_restart_recovers_verdict_and_unknown_ids(self):
        attempt = self.start_reviewed()
        self.arm_card(attempt, 'paper')
        preview = self.preview(attempt, 'A')
        alternate = self.preview(attempt, 'B')
        confirmed = self.confirm(attempt, preview.data['preview_id'], 'sub-1')
        self.assertEqual(confirmed.data['state'], 'confirmed')
        self.restart_web()
        self.restart_desk()
        lookup = self.status(attempt, 'sub-1')
        self.assertEqual((lookup.status, lookup.data['state']), (200, 'confirmed'))
        self.assertEqual(lookup.data['report_id'], confirmed.data['report_id'])
        same = self.confirm(attempt, preview.data['preview_id'], 'sub-1')
        self.assertEqual(same.data['state'], 'confirmed')
        conflict = self.confirm(attempt, alternate.data['preview_id'], 'sub-1')
        self.assertEqual(conflict.status, 409)
        self.assertEqual(conflict.data['error'], 'submission_conflict')
        self.assertEqual(self.status(attempt, 'missing').status, 404)
        self.assertEqual(self.withdraw(attempt, 'missing').status, 404)

    def test_06_legacy_entry_and_normal_mode_unchanged(self):
        reviewed = self.start_reviewed()
        self.arm_card(reviewed, 'paper')
        legacy = self.web_post('/answer', {'attempt_id': reviewed, 'fold_id': 'A'}, form=True)
        self.assertEqual(legacy.status, 409)
        self.assertIn('data-review-state="review_required"', legacy.text)
        self.assertEqual(self.report(attempt_id=reviewed).status, 404)
        # ordinary practice keeps its original answer contract
        normal, _ = self.start()
        self.assertEqual(self.answer(normal, 'A').status, 201)
        self.assertEqual(self.report(attempt_id=normal).status, 200)

    def test_07_preview_pending_when_card_unverifiable(self):
        attempt = self.start_reviewed()
        self.arm_card(attempt, 'paper')
        status = DeskGate.arm(self.link.server, 'GET', '/status', drop_reply=True)
        pending = self.preview(attempt, 'A')
        self.assertEqual((pending.status, pending.data['state']), (202, 'pending'))
        self.assertNotIn('preview_id', pending.data)
        self.assertTrue(status.forwarded.is_set())
        ready = self.preview(attempt, 'A')
        self.assertEqual(ready.status, 200)
        self.assertIn('preview_id', ready.data)
        print('核对交件·失答核回：卡况待查预览=' + str(pending.status)
              + '，核回预览=' + str(ready.status))


def main():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ReviewedSubmissionTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
