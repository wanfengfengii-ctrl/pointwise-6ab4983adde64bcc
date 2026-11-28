from http.client import HTTPException
import json
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener


class DeskUnreachable(Exception):
    """The web side could not reach the desk to verify or seal the card."""


TIMEOUT = 1.5


class DeskRefused(Exception):
    """The desk answered with a business refusal."""

    def __init__(self, status, code, message=''):
        super().__init__(message or code)
        self.status = status
        self.code = code
        self.message = message


def _post(desk_url, path, payload):
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    request = Request(desk_url + path, data=body, method='POST',
                      headers={'Content-Type': 'application/json'})
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(request, timeout=TIMEOUT) as response:
            return json.loads(response.read(65537))
    except HTTPError as error:
        try:
            document = json.loads(error.read(65537))
        except (ValueError, OSError):
            document = {}
        finally:
            error.close()
        code = document.get('error', 'desk_refused') if isinstance(document, dict) else 'desk_refused'
        if error.code in (502, 503, 504) or code in ('desk_unreachable', 'desk_link_unavailable'):
            raise DeskUnreachable('桌端暂不可达')
        raise DeskRefused(error.code, code,
                          document.get('message', '') if isinstance(document, dict) else '')
    except (URLError, OSError, HTTPException):
        raise DeskUnreachable('桌端暂不可达')
    except (UnicodeDecodeError, ValueError):
        raise DeskUnreachable('桌端回执无法读取')


def lock_review(desk_url, card_id, submission_id, state, face=None, origin=None):
    payload = {'card_id': card_id, 'submission_id': submission_id, 'state': state}
    if state == 'revealed':
        payload['face'] = face
        payload['origin_action_id'] = origin
    elif state == 'returned':
        payload['origin_action_id'] = origin
    return _post(desk_url, '/review-lock', payload)


def release_review(desk_url, card_id, submission_id):
    return _post(desk_url, '/review-release',
                 {'card_id': card_id, 'submission_id': submission_id})
