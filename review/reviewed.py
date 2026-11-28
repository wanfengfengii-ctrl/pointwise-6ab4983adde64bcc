from dataclasses import dataclass

from catalog.publication import load_exercise
from common import DomainError, identifier, write_transaction
from lesson.card_evidence import read_card_evidence
from lesson.card_issue import find_issued_card
from lesson.desk_client import DeskRefused, DeskUnreachable, lock_review, release_review
from lesson.ledger import list_received_clues
from lesson.session import load_attempt, require_active_attempt, seal_attempt
from review.judging import judge_answer
from review.report import Report, seal_report
from review.submissions import (Preview, create_pending_submission, delete_submission,
                                find_submission, finish_submission, mark_desk_sealed,
                                pending_for_attempt, require_preview, require_submission,
                                save_preview)
from review.timeline import build_entries


VERIFIABLE_CARD_STATES = ('open', 'revealed', 'returned')


@dataclass(frozen=True)
class ReviewedOutcome:
    status: int
    state: str
    document: dict
    message: str = ''
    preview: Preview | None = None


def _pending_document(attempt_id, submission_id, preview_id):
    return {'attempt_id': attempt_id, 'submission_id': submission_id,
            'preview_id': preview_id, 'state': 'pending'}


def _review_required(attempt_id, message):
    return ReviewedOutcome(409, 'review_required',
                           {'error': 'review_required', 'message': message,
                            'attempt_id': attempt_id}, message)


def _submission_outcome(submission):
    return ReviewedOutcome(202 if submission.state == 'pending' else 200,
                           submission.state, submission.document())


def _require_reviewed(attempt):
    if attempt.mode != 'reviewed':
        raise DomainError('not_reviewed', '本场不是核对交件练习', 409)
    return attempt


def preview_answer(db, attempt_id, fold_id, desk_url):
    fold_id = identifier(fold_id, '折法')
    attempt = _require_reviewed(load_attempt(db, attempt_id))
    require_active_attempt(attempt)
    version = load_exercise(db, attempt.version_id)
    if fold_id not in version.fold_ids:
        raise DomainError('unknown_fold', '所审折法不在本场候选中', 422)
    card = find_issued_card(db, attempt_id)
    evidence = read_card_evidence(db, card, desk_url)
    if card is None or evidence.state not in VERIFIABLE_CARD_STATES:
        return ReviewedOutcome(202, 'pending',
                               {'attempt_id': attempt_id, 'state': 'pending'},
                               '卡况待查，请重新预览')
    receipts = list_received_clues(db, attempt_id)
    entries = build_entries(receipts, card, evidence)
    with write_transaction(db):
        preview_id = save_preview(db, attempt_id, fold_id, card, evidence.state, entries,
                                  len(receipts))
    preview = require_preview(db, attempt_id, preview_id)
    return ReviewedOutcome(200, evidence.state, preview.document(), preview=preview)


def _desk_fact(entries, state):
    for entry in entries:
        if entry.source != 'desk':
            continue
        if state == 'revealed' and entry.event == 'revealed':
            return entry.face, entry.reference
        if state == 'returned' and entry.event == 'returned':
            return None, entry.reference
    return None, None


def _sign(db, attempt, submission):
    version = load_exercise(db, attempt.version_id)
    judgment = judge_answer(version, submission.fold_id)
    answer_id = f'answer-{attempt.attempt_id}'
    report_id = f'report-{attempt.attempt_id}'
    db.execute('INSERT INTO answers VALUES (?, ?, ?, ?, ?)',
               (answer_id, attempt.attempt_id, version.version_id, judgment.fold_id,
                int(judgment.correct)))
    seal_report(db, Report(report_id, answer_id, attempt.attempt_id, version.version_id,
                           judgment, submission.reviewed_card_state, submission.reviewed_entries))
    seal_attempt(db, attempt.attempt_id)
    finish_submission(db, submission.submission_id, 'confirmed', answer_id, report_id)


def _confirm_pending(db, attempt, submission, desk_url):
    """Resolve one pending reviewed submission.

    Everything runs inside a single write transaction *including* the desk lock,
    so a concurrent withdraw is fully serialised against it.  A lost desk reply
    leaves the row pending and returns ``202``; a desk refusal that means the
    card moved on abandons the submission and asks for a fresh review.
    """
    with write_transaction(db):
        current = find_submission(db, attempt.attempt_id, submission.submission_id)
        if current is None:
            return _review_required(attempt.attempt_id, '交件已撤回或失效，请重新预览')
        if current.state != 'pending':
            return _submission_outcome(current)
        if load_attempt(db, attempt.attempt_id).sealed:
            delete_submission(db, current.submission_id)
            return _review_required(attempt.attempt_id, '本场练习已封存，请重新预览')
        receipts = list_received_clues(db, current.attempt_id)
        if len(receipts) != current.web_mark:
            delete_submission(db, current.submission_id)
            return _review_required(attempt.attempt_id, '网页领用已有变化，请重新预览')
        face, origin = _desk_fact(current.reviewed_entries, current.reviewed_card_state)
        try:
            lock_review(desk_url, current.card_id, current.submission_id,
                        current.reviewed_card_state, face, origin)
        except DeskUnreachable:
            return ReviewedOutcome(202, 'pending',
                                   _pending_document(current.attempt_id, current.submission_id,
                                                     current.preview_id),
                                   '桌端暂不可达，交件待定')
        except DeskRefused as error:
            delete_submission(db, current.submission_id)
            if error.code in ('review_changed', 'review_conflict'):
                return _review_required(attempt.attempt_id, '桌端卡况已变，请重新预览')
            return _review_required(attempt.attempt_id, '桌端未能核对所审卡况，请重新预览')
        mark_desk_sealed(db, current.submission_id)
        _sign(db, attempt, current)
    return _submission_outcome(require_submission(db, attempt.attempt_id, submission.submission_id))


def confirm_answer(db, attempt_id, preview_id, submission_id, desk_url):
    preview_id = identifier(preview_id, '预览号')
    submission_id = identifier(submission_id, '交件号')
    attempt = _require_reviewed(load_attempt(db, attempt_id))
    existing = find_submission(db, attempt_id, submission_id)
    if existing is not None:
        if existing.preview_id != preview_id:
            return ReviewedOutcome(409, 'conflict',
                                   {'error': 'submission_conflict',
                                    'message': '交件号已绑定另一预览', 'attempt_id': attempt_id},
                                   '交件号已绑定另一预览')
        if existing.state in ('confirmed', 'withdrawn'):
            return _submission_outcome(existing)
        return _confirm_pending(db, attempt, existing, desk_url)
    preview = require_preview(db, attempt_id, preview_id)
    require_active_attempt(attempt)
    try:
        with write_transaction(db):
            other = pending_for_attempt(db, attempt_id)
            if other is not None:
                raise DomainError('submission_pending', '本场已有待定交件', 409)
            if find_submission(db, attempt_id, submission_id) is not None:
                raise DomainError('submission_pending', '交件号已被占用', 409)
            receipts = list_received_clues(db, attempt_id)
            if len(receipts) != preview.web_mark:
                raise DomainError('review_required', '网页领用已有变化，请重新预览', 409)
            submission = create_pending_submission(db, submission_id, attempt_id, preview,
                                                   preview.web_mark)
    except DomainError as error:
        if error.code == 'review_required':
            return _review_required(attempt_id, str(error))
        if error.code in ('submission_pending', 'submission_conflict'):
            return ReviewedOutcome(409, 'pending',
                                   {'error': error.code, 'message': str(error),
                                    'attempt_id': attempt_id})
        raise
    return _confirm_pending(db, attempt, submission, desk_url)


def submission_status(db, attempt_id, submission_id):
    load_attempt(db, attempt_id)
    return _submission_outcome(require_submission(db, attempt_id, submission_id))


def withdraw_answer(db, attempt_id, submission_id, desk_url):
    load_attempt(db, attempt_id)
    with write_transaction(db):
        submission = find_submission(db, attempt_id, submission_id)
        if submission is None:
            raise DomainError('unknown_submission', '找不到该核对交件', 404)
        if submission.state == 'confirmed':
            document = {'error': 'already_confirmed', 'message': '交件已确认，不能撤回',
                        'attempt_id': attempt_id, 'submission_id': submission.submission_id,
                        'state': 'confirmed', 'answer_id': submission.answer_id,
                        'report_id': submission.report_id}
            return ReviewedOutcome(409, 'confirmed', document, '交件已确认，不能撤回')
        if submission.state == 'withdrawn':
            return _submission_outcome(submission)
        if submission.card_id is not None:
            try:
                release_review(desk_url, submission.card_id, submission.submission_id)
            except DeskUnreachable:
                return ReviewedOutcome(202, 'pending',
                                       _pending_document(attempt_id, submission.submission_id,
                                                         submission.preview_id),
                                       '桌端暂不可达，撤回待定')
            except DeskRefused as error:
                if error.code == 'review_conflict':
                    return ReviewedOutcome(409, 'review_required',
                                           {'error': 'review_conflict',
                                            'message': '卡片被另一交件锁定',
                                            'attempt_id': attempt_id},
                                           '卡片被另一交件锁定')
                if error.code != 'unknown_card':
                    raise DomainError('desk_refused', '桌端拒绝办理撤回', 409)
        finish_submission(db, submission.submission_id, 'withdrawn')
    return _submission_outcome(require_submission(db, attempt_id, submission_id))
