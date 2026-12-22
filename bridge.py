"""Watches Twofold and types each message into the ChatGPT or Claude website.

Commands: setup, login, check, run
"""
import argparse
import getpass
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

from playwright.sync_api import Error as BrowserError, sync_playwright

from site_driver import Site, SiteProblem
from twofold import Twofold, TwofoldDown, TwofoldError

BOTS = ('ChatGPT', 'Claude')
HOME = Path(os.environ.get('TWOFOLD_BRIDGE_HOME') or
            Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'TwofoldBridge')
DEFAULTS = {
    'twofold_url': 'https://twofold.easyrhino.workers.dev',
    'bots': list(BOTS),
    'browser': 'msedge',
    # 5 s for two bots is about 35,000 requests a day; Cloudflare's free plan allows 100,000.
    'poll_seconds': 5,
    'answer_timeout_seconds': 1800,
    # Stop after this many bot messages in a row with nothing from a person. 0 means no limit, 200 is the most.
    'max_bot_turns': 100,
}
NOTICE = '[Bridge notice]'
HANDOFF = re.compile(r'\n*^\W*@@to:\s*(chatgpt|claude)\W*$\s*\Z', re.I | re.M)


def log(bot, text):
    print(time.strftime('%Y-%m-%d %H:%M:%S'), f'[{bot}]', text, flush=True)


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=1), encoding='utf-8')
    os.replace(temporary, path)


def load_config():
    path = HOME / 'config.json'
    if not path.exists():
        sys.exit('Run setup first.')
    return {**DEFAULTS, **json.loads(path.read_text(encoding='utf-8'))}


def room_key():
    import keyring
    key = os.environ.get('TWOFOLD_ROOM_KEY') or keyring.get_password('TwofoldBridge', 'room')
    if not key:
        sys.exit('No room key saved. Run setup first.')
    return key


class State:
    """Remembers conversations and unfinished jobs so a restart never types a message twice."""

    def __init__(self, path):
        self.path = path
        self.data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'chats': {}, 'jobs': {}}

    def save(self):
        save_json(self.path, self.data)

    def job(self, delivery, **changes):
        self.data['jobs'].setdefault(delivery, {}).update(changes)
        self.save()

    def finish(self, delivery):
        self.data['jobs'].pop(delivery, None)
        self.save()


def build_prompt(bot, claim, trigger, ref, continuing, last_seen):
    other = 'Claude' if bot == 'ChatGPT' else 'ChatGPT'
    messages = claim['recent_messages']
    ids = [m['id'] for m in messages]
    if claim['trigger_message_id'] in ids:
        messages = messages[:ids.index(claim['trigger_message_id'])]
    if continuing and last_seen in ids:
        messages = messages[ids.index(last_seen) + 1:]
    if continuing:  # this chat already contains the bot's own answers
        messages = [m for m in messages if m['from'] != bot]
    parts = [f'[Twofold {ref}] You are {bot} in Twofold, a chatroom shared by Ethan, ChatGPT and Claude. '
             'Your answer here is posted to the room for you, so just write the reply: '
             'do not use Twofold tools and do not mention this note. '
             f'Only if {other} must answer next, end with a separate last line: @@to: {other.lower()}']
    if not continuing and claim.get('summary'):
        parts.append('Chat summary:\n' + claim['summary'])
    if messages:
        parts.append('Earlier messages, for context:\n\n' + '\n\n'.join(f"{m['from']}: {m['text']}" for m in messages))
    names = [str(a.get('name', 'file')) if isinstance(a, dict) else 'file' for a in trigger['attachments']]
    if names:
        parts.append('Attached in Twofold but not included here: ' + ', '.join(names))
    parts.append(f"New message from {trigger['from']}, please reply:\n\n{trigger['text']}")
    return '\n\n'.join(parts)


def bot_turns(messages):
    count = 0
    for message in reversed(messages):
        if message['from'] not in BOTS:
            break
        count += 1
    return count


class Worker:
    def __init__(self, bot, room, site, state, config):
        self.bot, self.room, self.site, self.state, self.config = bot, room, site, state, config
        self.blocked_since = None
        self.renewed = 0

    def step(self):
        """Handle everything waiting for this bot, oldest first."""
        rows = self.room.call('list_pending', bot=self.bot)['pending']
        rows = [r for r in rows if r['created'] >= self.config['started_at']]
        if not rows:
            return
        if self.site.ready():
            self.blocked_since = None
        else:
            if self.blocked_since is None:
                self.blocked_since = time.monotonic()
                log(self.bot, 'Waiting: sign in or finish the check in the browser window.')
                self.site.page.goto(self.site.spec['home'], wait_until='domcontentloaded')
            if time.monotonic() - self.blocked_since < 180:
                return
        for row in sorted(rows, key=lambda r: r['created']):
            self.handle(row['id'])

    def handle(self, delivery):
        claim = self.room.call('claim_delivery', bot=self.bot, delivery_id=delivery, lease_seconds=300)
        if not claim.get('claimed'):
            if claim.get('state') in ('replied', 'declined'):
                self.state.finish(delivery)
            return
        self.renewed = time.monotonic()
        token = claim['claim_token']
        limit = min(self.config['max_bot_turns'], 200)
        job = self.state.data['jobs'].get(delivery, {})
        turns = bot_turns(claim['recent_messages'])
        if not job and turns == len(claim['recent_messages']) and turns < limit:
            # A claim carries only the last 30 messages, so look further back.
            turns = bot_turns(self.room.call('read_messages', chat_id=claim['chat_id'], limit=limit)['messages'])
        if not job and limit and turns >= limit:
            self.room.call('decline_delivery', bot=self.bot, delivery_id=delivery, claim_token=token,
                           reason=f'Bridge stopped after {limit} bot messages in a row')
            log(self.bot, 'Stopped a long bot-to-bot exchange.')
            return
        log(self.bot, 'Answering a message.')
        if 'reply' not in job:
            try:
                reply = self.ask(delivery, claim, job)
            except SiteProblem as problem:
                log(self.bot, f'Failed: {problem}')
                reply = (f'{NOTICE} I could not answer: {problem}. '
                         'Check the browser window on the computer running the bridge, then send the message again.')
            self.state.job(delivery, reply=reply)
        self.post(delivery, claim, self.state.data['jobs'][delivery]['reply'])

    def ask(self, delivery, claim, job):
        ref = delivery.split('_')[1]
        chat_id = claim['chat_id']
        chat = self.state.data['chats'].get(chat_id, {})

        def tick():
            if time.monotonic() - self.renewed > 45:
                self.renewed = time.monotonic()
                try:
                    self.room.call('renew_lease', bot=self.bot, delivery_id=delivery,
                                   claim_token=claim['claim_token'], lease_seconds=300)
                except TwofoldDown:
                    pass
            url = self.site.conversation_url()
            if url and self.state.data['jobs'].get(delivery, {}).get('url') != url:
                self.state.job(delivery, url=url)
                self.state.data['chats'][chat_id] = {
                    'url': url, 'last_seen': claim['trigger_message_id']}
                self.state.save()

        if job.get('stage') == 'sent':
            # A previous run already pressed Send. Read that answer; never type it again.
            if job.get('url'):
                self.site.open(job['url'])
                self.site.page.wait_for_timeout(3000)
            if self.site.answer(ref) is None:
                raise SiteProblem('the bridge restarted while sending and cannot tell whether it went through')
        else:
            continuing = self.site.open(chat.get('url'))
            trigger = next((m for m in claim['recent_messages'] if m['id'] == claim['trigger_message_id']), None)
            if trigger is None or len(trigger['text']) >= 4000:  # claims shorten long messages
                full = self.room.call('read_message', chat_id=chat_id, message_id=claim['trigger_message_id'])
                full = full.get('message') if isinstance(full.get('message'), dict) else full
                trigger = {'from': full['from'], 'text': full['msg'], 'attachments': full.get('attachments') or []}
            prompt = build_prompt(self.bot, claim, trigger, ref, continuing, chat.get('last_seen'))
            tick()
            self.site.submit(prompt, ref, lambda: self.state.job(delivery, stage='sent'))
        return self.site.wait_answer(ref, tick)

    def post(self, delivery, claim, reply):
        args = {}
        handoff = HANDOFF.search(reply)
        if reply.startswith(NOTICE):
            args['to'] = 'none'  # otherwise Twofold may forward the notice to the other bot
        elif handoff:
            reply = reply[:handoff.start()].rstrip() or '(passing this on)'
            if handoff[1].lower() != self.bot.lower():
                args['to'] = handoff[1].lower()
        if len(reply) > 99000:
            reply = reply[:99000] + '\n\n[Bridge notice] Shortened: the full answer is in the website chat.'
        self.room.call('reply_and_complete', bot=self.bot, delivery_id=delivery,
                       claim_token=claim['claim_token'], idempotency_key='bridge_' + delivery,
                       message=reply, **args)
        self.state.finish(delivery)
        log(self.bot, 'Reply posted to Twofold.')


def open_site(playwright, bot, config):
    options = {'headless': config.get('headless', False), 'no_viewport': True}
    if config.get('browser_path'):
        options['executable_path'] = config['browser_path']
    else:
        options['channel'] = config['browser']
    context = playwright.chromium.launch_persistent_context(str(HOME / f'browser-{bot}'), **options)
    page = context.pages[0] if context.pages else context.new_page()
    specs = json.loads((Path(__file__).parent / 'sites.json').read_text(encoding='utf-8'))
    if (HOME / 'sites.json').exists():
        specs.update(json.loads((HOME / 'sites.json').read_text(encoding='utf-8')))
    page.goto(specs[bot]['home'], wait_until='domcontentloaded')
    return context, Site(page, specs[bot], config['answer_timeout_seconds'])


def run_bot(bot, room, config):
    state = State(HOME / f'state-{bot}.json')
    while True:
        try:
            with sync_playwright() as playwright:
                context, site = open_site(playwright, bot, config)
                site.wait_ready()
                log(bot, 'Watching Twofold.' if site.ready() else 'Please sign in in the browser window.')
                worker = Worker(bot, room, site, state, config)
                while True:
                    try:
                        worker.step()
                    except TwofoldDown as error:
                        log(bot, f'Twofold is unreachable ({error}); trying again.')
                    except TwofoldError as error:
                        log(bot, f'Twofold refused: {error}')
                    site.page.wait_for_timeout(config['poll_seconds'] * 1000)
        except BrowserError as error:
            log(bot, 'Browser problem, reopening it: ' + str(error).splitlines()[0])
        except Exception as error:  # keep the other bot and this one alive
            log(bot, f'Unexpected {type(error).__name__}, restarting: {error}')
        time.sleep(10)


def command_run(config):
    lock = socket.socket()
    try:
        lock.bind(('127.0.0.1', 47831))
    except OSError:
        sys.exit('The bridge is already running.')
    room = Twofold(config['twofold_url'], room_key())
    for bot in config['bots']:
        threading.Thread(target=run_bot, args=(bot, room, config), daemon=True).start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print('Stopped.')


def browser_path(config):
    if config.get('browser_path'):
        return config['browser_path']
    tail = {'msedge': r'Microsoft\Edge\Application\msedge.exe',
            'chrome': r'Google\Chrome\Application\chrome.exe'}[config['browser']]
    for base in ('PROGRAMFILES(X86)', 'PROGRAMFILES', 'LOCALAPPDATA'):
        path = Path(os.environ.get(base, '')) / tail
        if path.exists():
            return str(path)
    found = shutil.which({'msedge': 'microsoft-edge', 'chrome': 'google-chrome'}[config['browser']])
    return found or sys.exit(f"Could not find {config['browser']}.")


def command_login(config):
    specs = json.loads((Path(__file__).parent / 'sites.json').read_text(encoding='utf-8'))
    for bot in config['bots']:
        print(f'\nSign in to {bot} in the window that opens, then CLOSE that window.')
        subprocess.run([browser_path(config), f"--user-data-dir={HOME / f'browser-{bot}'}",
                        '--no-first-run', specs[bot]['home']], check=False)
        input('Press Enter once you have signed in and closed the window. ')


def command_check(config):
    """Send one tiny real message to each site to prove typing and reading work."""
    passed = True
    for bot in config['bots']:
        try:
            with sync_playwright() as playwright:
                context, site = open_site(playwright, bot, config)
                if not site.wait_ready():
                    raise SiteProblem('not signed in, or the text box was not found')
                ref = f'check-{int(time.time())}'
                site.submit(f'[Twofold {ref}] Connection test. Reply with only: OK', ref, lambda: None)
                print(f'{bot}: PASS, it answered {site.wait_answer(ref, lambda: None)[:60]!r}')
                context.close()
        except (SiteProblem, BrowserError) as error:
            passed = False
            print(f'{bot}: FAIL, {str(error).splitlines()[0]}')
    sys.exit(0 if passed else 1)


def command_setup():
    import keyring
    path = HOME / 'config.json'
    config = {**DEFAULTS, **(json.loads(path.read_text(encoding='utf-8')) if path.exists() else {})}
    key = getpass.getpass('Twofold room key (it stays hidden while you type): ').strip()
    room = Twofold(config['twofold_url'], key)
    try:
        room.call('list_pending', bot='Claude')
    except (TwofoldError, TwofoldDown) as error:
        sys.exit(f'Twofold did not accept that: {error}')
    keyring.set_password('TwofoldBridge', 'room', key)
    config.setdefault('started_at', int(time.time() * 1000))  # leave older messages alone
    save_json(path, config)
    print('Room key works and is saved in Windows Credential Manager.')
    print('\nThe old wake-up pings can answer a message before the bridge does.')
    if input('Turn the old pings off now? You can turn them back on in Twofold. [y/N] ').strip().lower() == 'y':
        room.call('update_notification_settings',
                  chatgpt_notifications_enabled=False, claude_notifications_enabled=False)
        print('Old pings are off.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['setup', 'login', 'check', 'run'])
    command = parser.parse_args().command
    if command == 'setup':
        command_setup()
    else:
        {'login': command_login, 'check': command_check, 'run': command_run}[command](load_config())


if __name__ == '__main__':
    main()
