"""End-to-end tests: a fake Twofold and a fake chat website, driven by real Chromium."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import time

from playwright.sync_api import sync_playwright
import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import bridge
from site_driver import Site
from twofold import Twofold, TwofoldDown, TwofoldError

MSG = '11111111-1111-1111-1111-111111111111'
DLV = f'dlv_{MSG}_chatgpt'
SPEC = {'conversation': '/c/', 'composer': '#box', 'send': '#send', 'stop': '#stop', 'user': '.user',
        'assistant': '.assistant', 'signed_out': '.login', 'ignore': ''}


class Room:
    """Follows the live Worker's rules for claims, leases and single replies."""

    def __init__(self):
        self.state, self.token, self.replies, self.calls = 'pending', None, [], []
        self.fail_posts = 0
        self.messages = [{'id': MSG, 'from': 'Ethan', 'to': ['chatgpt'], 'text': 'Line one\nLine two',
                          'attachments': []}]

    def tool(self, name, a):
        self.calls.append(name)
        if a.pop('room_key') != 'k':
            raise ValueError('Invalid room key')
        if name == 'list_pending':
            return {'pending': [{'id': DLV, 'created': 10}] if self.state == 'pending' else []}
        if name == 'claim_delivery':
            if self.state != 'pending':
                return {'claimed': False, 'state': self.state}
            self.state, self.token = 'claimed', f'token-{len(self.calls):016}'
            return {'claimed': True, 'claim_token': self.token, 'chat_id': 'main', 'summary': 'Old plan',
                    'trigger_message_id': MSG, 'recent_messages': self.messages[-30:]}
        if name == 'read_messages':
            return {'messages': self.messages[-a['limit']:]}
        if a.get('claim_token') != self.token:
            raise ValueError('stale token')
        if name == 'reply_and_complete':
            if self.fail_posts:
                self.fail_posts -= 1
                raise ConnectionError
            self.state = 'replied'
            self.replies.append(a)
        if name == 'decline_delivery':
            self.state = 'declined'
        return {'ok': True}


@pytest.fixture
def servers():
    room = Room()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, code, kind, body):
            self.send_response(code)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.send(200, 'text/html', (Path(__file__).parent / 'fake_site.html').read_bytes())

        def do_POST(self):
            params = json.loads(self.rfile.read(int(self.headers['Content-Length'])))['params']
            try:
                result = {'structuredContent': room.tool(params['name'], params['arguments'])}
            except ConnectionError:
                return self.send(503, 'text/plain', b'')
            except ValueError as error:
                result = {'isError': True, 'content': [{'type': 'text', 'text': str(error)}]}
            self.send(200, 'application/json', json.dumps({'result': result}).encode())

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield room, f'http://127.0.0.1:{server.server_port}'
    server.shutdown()


@pytest.fixture
def page():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get('TEST_CHROMIUM'))
        yield browser.new_page()
        browser.close()


def worker(room_url, page, tmp_path, mode='ok', **config):
    page.goto(room_url + '/')
    page.evaluate('m => localStorage.mode = m', mode)
    page.goto(room_url + '/')
    site = Site(page, {**SPEC, 'home': room_url + '/'}, answer_timeout=20, settle=1, silent=2)
    return bridge.Worker('ChatGPT', Twofold(room_url, 'k', tries=1), site, bridge.State(tmp_path / 's.json'),
                         {**bridge.DEFAULTS, 'started_at': 0, **config})


def test_types_message_and_posts_formatted_answer_once(servers, page, tmp_path):
    room, url = servers
    w = worker(url, page, tmp_path)
    w.step()
    w.step()
    assert [r['message'] for r in room.replies] == [
        '## Plan\n\nUse **this**:\n\n```python\ndef f():\n    return 1\n```\n\n- one\n- two']
    assert 'to' not in room.replies[0]
    typed = page.locator('.user').inner_text()
    assert 'Line one\nLine two' in typed and 'Old plan' in typed
    assert w.state.data['chats']['main']['url'].startswith(url + '/c/') and not w.state.data['jobs']


def test_second_message_continues_same_website_chat(servers, page, tmp_path):
    room, url = servers
    w = worker(url, page, tmp_path)
    w.step()
    first, room.state = page.url, 'pending'
    new = '22222222-2222-2222-2222-222222222222'
    room.messages.append({'id': new, 'from': 'Ethan', 'text': 'Next', 'attachments': []})
    claim = {'recent_messages': room.messages, 'trigger_message_id': new, 'chat_id': 'main', 'claim_token': room.token}
    w.ask(f'dlv_{new}_chatgpt', claim, {})
    assert page.url == first and page.locator('.user').count() == 2
    assert 'Line one' not in page.locator('.user').last.inner_text()


def test_handoff_line_routes_to_other_bot(servers, page, tmp_path):
    room, url = servers
    worker(url, page, tmp_path, 'handoff').step()
    assert room.replies[0]['to'] == 'claude' and '@@to' not in room.replies[0]['message']


def test_failed_post_is_retried_without_typing_again(servers, page, tmp_path):
    room, url = servers
    room.fail_posts = 1
    with pytest.raises(TwofoldDown):
        worker(url, page, tmp_path).step()
    room.state = 'pending'  # the lease ran out
    worker(url, page, tmp_path).step()
    assert len(room.replies) == 1 and page.evaluate('localStorage.sends') == '1'


def test_restart_after_send_reads_existing_answer(servers, page, tmp_path):
    room, url = servers
    w = worker(url, page, tmp_path)
    w.site.wait_answer = lambda ref, tick: (tick(), 1 / 0)
    with pytest.raises(ZeroDivisionError):
        w.step()
    page.wait_for_timeout(2500)
    room.state = 'pending'
    worker(url, page, tmp_path).step()
    assert room.replies[0]['message'].startswith('## Plan') and page.evaluate('localStorage.sends') == '1'


def test_no_answer_posts_notice(servers, page, tmp_path):
    room, url = servers
    worker(url, page, tmp_path, 'silent').step()
    assert room.replies[0]['message'].startswith('[Bridge notice]') and room.replies[0]['to'] == 'none'


def test_signed_out_waits_then_tells_ethan(servers, page, tmp_path, monkeypatch):
    room, url = servers
    w = worker(url, page, tmp_path, 'signedout')
    w.step()
    assert 'claim_delivery' not in room.calls
    monkeypatch.setattr(w.site, 'wait_ready', lambda *_: False)
    w.blocked_since = time.monotonic() - 200
    w.step()
    assert 'sign-in' in room.replies[0]['message']


def test_old_messages_and_long_bot_loops_are_left_alone(servers, page, tmp_path):
    room, url = servers
    worker(url, page, tmp_path, started_at=11).step()
    assert room.calls == ['list_pending']
    room.messages = [{**room.messages[0], 'from': 'Claude'}] * 3
    worker(url, page, tmp_path, max_bot_turns=3).step()
    assert room.state == 'declined' and not room.replies


def test_wrong_key_is_an_error(servers):
    with pytest.raises(TwofoldError):
        Twofold(servers[1], 'bad', tries=1).call('list_pending')


@pytest.mark.parametrize('bots, stopped', [(99, False), (100, True)])
def test_default_limit_is_100_bot_messages(servers, page, tmp_path, bots, stopped):
    room, url = servers
    room.messages = [room.messages[0]] + [{**room.messages[0], 'from': 'Claude'}] * bots
    worker(url, page, tmp_path).step()
    assert (room.state == 'declined') == stopped and len(room.replies) == (0 if stopped else 1)
