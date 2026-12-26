"""Runs the iPad script in a real browser with stand-ins for the Userscripts app's GM functions."""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_bridge import MSG, SPEC, page, servers  # noqa: F401
import build_ipad

GM = """window.GM = {
  getValue: async (k, d) => localStorage['gm:' + k] === undefined ? d : JSON.parse(localStorage['gm:' + k]),
  setValue: async (k, v) => { localStorage['gm:' + k] = JSON.stringify(v); },
  xmlHttpRequest: o => fetch(o.url, {method: o.method, headers: o.headers, body: o.data})
    .then(async r => o.onload({status: r.status, responseText: await r.text()}), o.onerror)};
"""


def start(page, url, mode='ok', **times):
    script = build_ipad.build({'ChatGPT': {**SPEC, 'home': url + '/'}, 'Claude': {**SPEC, 'home': 'https://claude.ai/new'}}, url)
    for name, ms in {'poll': 200, 'settle': 800, 'silent': 2000, **times}.items():
        script = re.sub(rf'\b{name}: \d+', f'{name}: {ms}', script, count=1)
    page.goto(url + '/')
    page.evaluate("""m => { localStorage.mode = m; localStorage['gm:room-key'] = '"k"';
                            localStorage['gm:ChatGPT-started'] = '1'; }""", mode)
    page.add_init_script("addEventListener('DOMContentLoaded', () => {" + GM + script + '});')
    page.goto(url + '/')
    page.click('#twofold-bridge')


def finished(page, room, count=1):
    for _ in range(150):
        if len(room.replies) >= count:
            return room.replies
        page.wait_for_timeout(100)
    raise AssertionError((room.calls, page.inner_text('#twofold-bridge')))


def test_built_file_is_current():
    assert build_ipad.OUTPUT.read_text(encoding='utf-8') == build_ipad.build()


def test_answers_then_continues_same_chat(servers, page):  # noqa: F811
    room, url = servers
    start(page, url)
    assert finished(page, room)[0]['message'].startswith('## Plan\n\nUse **this**:\n\n```python\ndef f():\n    return 1\n```')
    first = page.url
    assert '/c/' in first and 'Line one\nLine two' in page.locator('.user').inner_text()
    room.messages[0] = {**room.messages[0], 'text': 'Next'}
    page.evaluate("localStorage.removeItem('gm:ChatGPT-job')")
    room.state = 'pending'
    finished(page, room, 2)
    assert page.url == first and page.locator('.user').count() == 2


def test_reload_while_answering_does_not_send_twice(servers, page):  # noqa: F811
    room, url = servers
    start(page, url, settle=2500)
    page.locator('.user').wait_for()
    page.locator('.assistant pre').wait_for()
    page.wait_for_timeout(900)
    page.reload()
    assert finished(page, room)[0]['message'].startswith('## Plan')
    assert page.evaluate('localStorage.sends') == '1' and len(room.replies) == 1


def test_expired_claim_is_taken_again(servers, page):  # noqa: F811
    room, url = servers
    start(page, url, settle=2500, renew=300)
    page.locator('.user').wait_for()
    room.state, room.token = 'pending', 'gone'
    assert finished(page, room)[0]['message'].startswith('## Plan')
    assert room.calls.count('claim_delivery') == 2 and page.evaluate('localStorage.sends') == '1'


def test_handoff_and_failure_notice(servers, page):  # noqa: F811
    room, url = servers
    start(page, url, 'handoff')
    assert finished(page, room)[0]['to'] == 'claude' and '@@to' not in room.replies[0]['message']
    page.evaluate("localStorage.mode = 'silent'; localStorage.removeItem('gm:ChatGPT-chats')")
    page.reload()
    room.messages[0]['id'] = MSG
    page.evaluate("Object.keys(localStorage).filter(k => k.startsWith('chat:')).forEach(k => delete localStorage[k])")
    room.state = 'pending'
    finished(page, room, 2)
    assert room.replies[1]['message'].startswith('[Bridge notice]') and room.replies[1]['to'] == 'none'


def test_signed_out_does_not_claim(servers, page):  # noqa: F811
    room, url = servers
    start(page, url, 'signedout')
    page.wait_for_function("document.querySelector('#twofold-bridge').textContent.includes('Needs you: sign in')")
    assert 'claim_delivery' not in room.calls


@pytest.mark.parametrize('bots, stopped', [(99, False), (100, True)])
def test_stops_after_100_bot_messages(servers, page, bots, stopped):  # noqa: F811
    room, url = servers
    room.messages = [room.messages[0]] + [{**room.messages[0], 'from': 'Claude'}] * bots
    start(page, url)
    if not stopped:
        finished(page, room)
        return
    for _ in range(100):
        if room.state == 'declined':
            break
        page.wait_for_timeout(100)
    assert room.state == 'declined' and not room.replies


def test_says_when_message_box_is_missing_and_recovers(servers, page):  # noqa: F811
    room, url = servers
    start(page, url, poll=1500)
    page.evaluate("window.saved = document.querySelector('#box'); saved.remove()")
    page.wait_for_function("document.querySelector('#twofold-bridge').textContent.includes('no message box')")
    assert 'claim_delivery' not in room.calls
    page.evaluate('document.body.append(saved)')
    finished(page, room)


@pytest.mark.parametrize('mode', ['nobutton', 'deadbutton'])
def test_sends_by_itself_with_enter_when_button_fails(servers, page, mode):  # noqa: F811
    room, url = servers
    start(page, url, mode)
    assert finished(page, room)[0]['message'].startswith('## Plan')
    assert page.evaluate('localStorage.sends') == '1'
