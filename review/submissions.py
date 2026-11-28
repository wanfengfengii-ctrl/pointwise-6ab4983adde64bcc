import json

from common import DomainError, identifier, json_text
from review.timeline import TimelineEntry


SUBMISSION_STATES = ('pending', 'confirmed', 'withdrawn')


def initialize_submissions(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS reviewed_previews (
            preview_id TEXT PRIMARY KEY,
            attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
            fold_id TEXT NOT NULL,
            card_id TEXT,
            card_state TEXT NOT NULL,
            entries TEXT NOT NULL,
            web_mark INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS reviewed_submissions (
            submission_id TEXT PRIMARY KEY,
            attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
            preview_id TEXT NOT NULL REFERENCES reviewed_previews(preview_id),
            fold_id TEXT NOT NULL,
            card_id TEXT,
            reviewed_card_state TEXT NOT NULL,
            reviewed_entries TEXT NOT NULL,
            web_mark INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('pending', 'confirmed', 'withdrawn')),
            desk_sealed INTEGER NOT NULL DEFAULT 0 CHECK(desk_sealed IN (0, 1)),
            answer_id TEXT,
            report_id TEXT,
            UNIQUE (attempt_id, submission_id)
        );
    ''')


def entry_document(entry):
    return {'source': entry.source, 'event': entry.event, 'reference': entry.reference,
            'clue_id': entry.clue_id, 'body': entry.body, 'sequence': entry.sequence,
            'request_id': entry.request_id, 'card_id': entry.card_id, 'face': entry.face}


def entries_document(entries):
    return json_text([entry_document(entry) for entry in entries])


def save_preview(db, attempt_id, fold_id, card, card_state, entries, web_mark):
    number = db.execute('SELECT COALESCE(MAX(rowid), 0) + 1 FROM reviewed_previews').fetchone()[0]
    preview_id = f'preview-{attempt_id}-{number}'
    db.execute('INSERT INTO reviewed_previews VALUES (?, ?, ?, ?, ?, ?, ?)',
               (preview_id, attempt_id, fold_id, card.card_id if card is not None else None,
                card_state, entries_document(entries), web_mark))
    return preview_id


class Preview:
    def __init__(self, row):
        self.preview_id = row['preview_id']
        self.attempt_id = row['attempt_id']
        self.fold_id = row['fold_id']
        self.card_id = row['card_id']
        self.card_state = row['card_state']
        self.entries = tuple(TimelineEntry(**entry) for entry in json.loads(row['entries']))
        self.web_mark = row['web_mark']

    def document(self):
        return {'attempt_id': self.attempt_id, 'preview_id': self.preview_id,
                'fold_id': self.fold_id, 'state': self.card_state,
                'entries': [entry_document(entry) for entry in self.entries]}


def find_preview(db, attempt_id, preview_id):
    preview_id = identifier(preview_id, '预览号')
    row = db.execute('SELECT * FROM reviewed_previews WHERE preview_id = ? AND attempt_id = ?',
                     (preview_id, attempt_id)).fetchone()
    return Preview(row) if row is not None else None


def require_preview(db, attempt_id, preview_id):
    preview = find_preview(db, attempt_id, preview_id)
    if preview is None:
        raise DomainError('unknown_preview', '找不到该预览', 404)
    return preview


class Submission:
    def __init__(self, row):
        self.submission_id = row['submission_id']
        self.attempt_id = row['attempt_id']
        self.preview_id = row['preview_id']
        self.fold_id = row['fold_id']
        self.card_id = row['card_id']
        self.reviewed_card_state = row['reviewed_card_state']
        self.reviewed_entries = tuple(TimelineEntry(**entry)
                                      for entry in json.loads(row['reviewed_entries']))
        self.web_mark = row['web_mark']
        self.state = row['state']
        self.desk_sealed = bool(row['desk_sealed'])
        self.answer_id = row['answer_id']
        self.report_id = row['report_id']

    def document(self):
        data = {'attempt_id': self.attempt_id, 'preview_id': self.preview_id,
                'submission_id': self.submission_id, 'state': self.state,
                'fold_id': self.fold_id}
        if self.answer_id is not None:
            data['answer_id'] = self.answer_id
        if self.report_id is not None:
            data['report_id'] = self.report_id
        return data


def find_submission(db, attempt_id, submission_id):
    submission_id = identifier(submission_id, '交件号')
    row = db.execute('SELECT * FROM reviewed_submissions WHERE attempt_id = ? AND submission_id = ?',
                     (attempt_id, submission_id)).fetchone()
    return Submission(row) if row is not None else None


def require_submission(db, attempt_id, submission_id):
    submission = find_submission(db, attempt_id, submission_id)
    if submission is None:
        raise DomainError('unknown_submission', '找不到该核对交件', 404)
    return submission


def pending_for_attempt(db, attempt_id):
    row = db.execute("SELECT * FROM reviewed_submissions WHERE attempt_id = ? AND state = 'pending'",
                     (attempt_id,)).fetchone()
    return Submission(row) if row is not None else None


def create_pending_submission(db, submission_id, attempt_id, preview, web_mark):
    db.execute('''INSERT INTO reviewed_submissions
                  VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, NULL, NULL)''',
               (submission_id, attempt_id, preview.preview_id, preview.fold_id, preview.card_id,
                preview.card_state, entries_document(preview.entries), web_mark))
    return require_submission(db, attempt_id, submission_id)


def mark_desk_sealed(db, submission_id):
    db.execute('UPDATE reviewed_submissions SET desk_sealed = 1 WHERE submission_id = ?',
               (submission_id,))


def finish_submission(db, submission_id, state, answer_id=None, report_id=None):
    updated = db.execute('''UPDATE reviewed_submissions SET state = ?, answer_id = ?, report_id = ?
                            WHERE submission_id = ? AND state = 'pending' ''',
                         (state, answer_id, report_id, submission_id))
    if updated.rowcount != 1:
        raise RuntimeError('核对交件没有可提交的待定记录')


def delete_submission(db, submission_id):
    db.execute('DELETE FROM reviewed_submissions WHERE submission_id = ? AND state = ?',
               (submission_id, 'pending'))
