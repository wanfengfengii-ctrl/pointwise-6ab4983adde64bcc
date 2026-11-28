from urllib.parse import urlencode

from common import esc, hidden, options
from review.answers import submit_answer


def render_answer_form(attempt_id, candidates):
    choices = options((fold_id, fold_id) for fold_id in candidates)
    return (f'<form method="post" action="/answer">{hidden("attempt_id", attempt_id)}'
            f'<label>实际折法 <select name="fold_id" required>{choices}</select></label>'
            '<button>提交折法并封存</button></form>')


def submit_answer_form(db, payload, desk_url):
    receipt = submit_answer(db, payload.get('attempt_id'), payload.get('fold_id'), desk_url)
    judgment = receipt.judgment
    correct = 'true' if judgment.correct else 'false'
    label = '正确' if judgment.correct else '错误'
    href = '/report?' + urlencode({'report_id': receipt.report_id})
    return (f'<article id="answer-result" data-answer="{esc(receipt.answer_id)}" '
            f'data-report="{esc(receipt.report_id)}" data-correct="{correct}">'
            f'<p>折法 {esc(judgment.fold_id)} · 判定{label}</p>'
            f'<p>答卷号 {esc(receipt.answer_id)}</p>'
            f'<a href="{esc(href)}">读取封存复盘</a></article>')


def _entries_table(entries):
    rows = []
    for entry in entries:
        source = '网页' if entry.source == 'web' else '桌端'
        event = {'clue': '正式领用', 'revealed': '实揭', 'returned': '未揭交回'}.get(entry.event, entry.event)
        rows.append(f'<tr><td>{source}</td><td>{event}</td><td>{esc(entry.reference)}</td>'
                    f'<td>{esc(entry.clue_id or "")}</td><td>{esc(entry.face or "")}</td>'
                    f'<td>{esc(entry.body or "")}</td></tr>')
    return ('<table><thead><tr><th>来源</th><th>事件</th><th>原号</th><th>提示</th>'
            f'<th>面</th><th>正文</th></tr></thead><tbody>{"".join(rows)}</tbody></table>')


def _result_article(submission):
    state = submission.state
    document = (f'<article id="answer-result" data-submission="{esc(submission.submission_id)}" '
                f'data-state="{esc(state)}"')
    if state == 'confirmed':
        href = '/report?' + urlencode({'report_id': submission.report_id})
        document += (f' data-answer="{esc(submission.answer_id)}" '
                     f'data-report="{esc(submission.report_id)}">'
                     f'<p>交件 {esc(submission.submission_id)} · 已确认</p>'
                     f'<p>答卷号 {esc(submission.answer_id)}</p>'
                     f'<a href="{esc(href)}">读取封存复盘</a></article>')
    elif state == 'withdrawn':
        document += (f'><p>交件 {esc(submission.submission_id)} · 已撤回</p>'
                     '<p>可继续练习或重新预览。</p></article>')
    else:
        document += f'><p>交件 {esc(submission.submission_id)} · 待定</p></article>'
    return document


def _preview_article(preview):
    return (f'<article id="review-preview" data-preview="{esc(preview.preview_id)}" '
            f'data-fold="{esc(preview.fold_id)}" data-card-state="{esc(preview.card_state)}">'
            f'<p>所审折法 {esc(preview.fold_id)} · 卡况 {esc(preview.card_state)}</p>'
            f'{_entries_table(preview.entries)}</article>')


def render_review_form(attempt_id, candidates, *, sealed=False, preview=None, submission=None):
    """Render the reviewed-mode controls.

    ``preview`` is a :class:`review.submissions.Preview` when the student has just
    previewed a fold; ``submission`` is a :class:`review.submissions.Submission`
    when a reviewed submission exists in any state.  ``sealed`` stops a fresh
    preview while the attempt still allows status lookups.
    """
    parts = []
    if preview is not None:
        parts.append(_preview_article(preview))
    if submission is not None:
        if submission.state == 'pending':
            parts.append(f'<p id="review-state" data-state="pending">交件 '
                         f'{esc(submission.submission_id)} 待定</p>')
            parts.append(f'<form method="post" action="/answer">{hidden("attempt_id", attempt_id)}'
                         f'{hidden("preview_id", submission.preview_id)}'
                         f'{hidden("submission_id", submission.submission_id)}'
                         '<button>原参续办</button></form>')
            parts.append(f'<form method="post" action="/answer/withdraw">{hidden("attempt_id", attempt_id)}'
                         f'{hidden("submission_id", submission.submission_id)}'
                         '<button>申请撤回</button></form>')
        else:
            parts.append(_result_article(submission))
    if preview is not None and submission is None and preview.card_state != 'pending' and not sealed:
        parts.append(f'<form method="post" action="/answer">{hidden("attempt_id", attempt_id)}'
                     f'{hidden("preview_id", preview.preview_id)}'
                     f'<label>交件号 <input name="submission_id" required></label>'
                     '<button>确认交件</button></form>')
    attempt_has_submission = submission is not None and submission.state in ('confirmed', 'withdrawn')
    if not sealed and not attempt_has_submission and (preview is None or preview.card_state == 'pending'):
        choices = options(((fold_id, fold_id) for fold_id in candidates),
                          preview.fold_id if preview is not None else None)
        parts.append(f'<form method="post" action="/answer/preview">{hidden("attempt_id", attempt_id)}'
                     f'<label>拟交折法 <select name="fold_id" required>{choices}</select></label>'
                     '<button>预览提示与卡面</button></form>')
    return ''.join(parts)
