from dataclasses import dataclass

from common import DomainError, identifier, write_transaction
from desk.card import get_card


@dataclass(frozen=True)
class LockSnapshot:
    card_id: str
    submission_id: str
    lock_state: str
    state: str
    face: str | None
    clue_id: str | None
    origin_action_id: str | None

    def document(self):
        return {
            'card_id': self.card_id, 'submission_id': self.submission_id,
            'lock_state': self.lock_state, 'state': self.state, 'face': self.face,
            'clue_id': self.clue_id, 'origin_action_id': self.origin_action_id,
        }


def initialize_review_locks(db):
    db.execute('''CREATE TABLE IF NOT EXISTS reviewed_locks (
        card_id TEXT PRIMARY KEY REFERENCES desk_cards(card_id),
        submission_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('sealed', 'released'))
    )''')


def _lock_row(db, card_id):
    return db.execute('SELECT * FROM reviewed_locks WHERE card_id = ?', (card_id,)).fetchone()


def _snapshot(card, submission_id, lock_state):
    clue_id = card.faces[card.face]['clue_id'] if card.face is not None else None
    return LockSnapshot(card.card_id, submission_id, lock_state, card.state, card.face,
                        clue_id, card.origin_action_id)


def is_sealed(db, card_id):
    row = _lock_row(db, card_id)
    return row is not None and row['state'] == 'sealed'


def _matches(card, expect_state, expect_face, expect_origin):
    if card.state != expect_state:
        return False
    if expect_state in ('revealed', 'returned'):
        if card.origin_action_id != expect_origin:
            return False
    if expect_state == 'revealed':
        if card.face != expect_face:
            return False
    return True


def lock_review(db, card_id, submission_id, expect_state, expect_face=None, expect_origin=None):
    """Atomically seal a card for one reviewed submission.

    ``expect_state`` (with ``expect_face`` / ``expect_origin`` when the card was
    opened) is the card fact recorded by the reviewed preview.  If the card has
    moved on since the preview the lock is refused so that the web side can send
    the student back to review.  Repeating the same submission is idempotent;
    another submission cannot seal a card that is currently sealed by one.
    """
    card_id = identifier(card_id, '卡号')
    submission_id = identifier(submission_id, '交件号')
    if expect_state not in ('open', 'revealed', 'returned'):
        raise DomainError('invalid_expectation', '核对锁定需要可核实的卡况')
    if expect_state == 'open':
        expect_face = expect_origin = None
    else:
        expect_origin = identifier(expect_origin, '原动作号')
        if expect_state == 'revealed':
            expect_face = identifier(expect_face, '实揭面')
    with write_transaction(db):
        card = get_card(db, card_id)
        row = _lock_row(db, card_id)
        if row is not None:
            if row['state'] == 'sealed' and row['submission_id'] != submission_id:
                raise DomainError('review_conflict', '卡片已被另一笔核对交件锁定', 409)
            if row['state'] == 'sealed' and row['submission_id'] == submission_id:
                if not _matches(card, expect_state, expect_face, expect_origin):
                    raise DomainError('review_changed', '卡片实况已不同于所审预览', 409)
                return _snapshot(card, submission_id, 'sealed')
        if not _matches(card, expect_state, expect_face, expect_origin):
            raise DomainError('review_changed', '卡片实况已不同于所审预览', 409)
        if row is None:
            db.execute('INSERT INTO reviewed_locks VALUES (?, ?, ?)', (card_id, submission_id, 'sealed'))
        else:
            db.execute('UPDATE reviewed_locks SET submission_id = ?, state = ? WHERE card_id = ?',
                       (submission_id, 'sealed', card_id))
        return _snapshot(card, submission_id, 'sealed')


def release_review(db, card_id, submission_id):
    card_id = identifier(card_id, '卡号')
    submission_id = identifier(submission_id, '交件号')
    with write_transaction(db):
        card = get_card(db, card_id)
        row = _lock_row(db, card_id)
        if row is not None:
            if row['state'] == 'sealed' and row['submission_id'] != submission_id:
                raise DomainError('review_conflict', '卡片已被另一笔核对交件锁定', 409)
            db.execute('UPDATE reviewed_locks SET state = ? WHERE card_id = ?', ('released', card_id))
        return _snapshot(card, submission_id, 'released')
