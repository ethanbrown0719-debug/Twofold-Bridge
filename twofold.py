"""Small client for the Twofold room's existing MCP endpoint."""
import json
import time
import urllib.error
import urllib.request


class TwofoldError(Exception):
    """Twofold understood the request and refused it."""


class TwofoldDown(Exception):
    """Twofold could not be reached."""


class Twofold:
    def __init__(self, url, room_key, tries=4):
        self.url, self.room_key, self.tries = url.rstrip('/') + '/mcp', room_key, tries

    def call(self, tool, **args):
        body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
            'name': tool, 'arguments': {'room_key': self.room_key, **args}}}).encode()
        for attempt in range(self.tries):
            if attempt:
                time.sleep(2 ** attempt)
            request = urllib.request.Request(self.url, body, {
                'Content-Type': 'application/json', 'Accept': 'application/json',
                'User-Agent': 'twofold-bridge/1.0'})
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    reply = json.load(response)
                break
            except urllib.error.HTTPError as error:
                problem = f'HTTP {error.code}'
                if error.code < 500 and error.code != 429:
                    raise TwofoldError(problem) from None
            except (OSError, ValueError) as error:
                problem = type(error).__name__
        else:
            raise TwofoldDown(problem)
        if 'error' in reply:
            raise TwofoldError(str(reply['error'].get('message')))
        result = reply['result']
        if result.get('isError'):
            raise TwofoldError(result['content'][0]['text'])
        return result.get('structuredContent') or json.loads(result['content'][0]['text'])
