"""Builds the iPad Safari script. Run after changing sites.json, site_driver.py or ipad/template.js."""
import json
from pathlib import Path

from site_driver import ANSWER_JS

ROOT = Path(__file__).parent
OUTPUT = ROOT / 'ipad' / 'twofold-bridge.user.js'


def build(sites=None, twofold='https://twofold.easyrhino.workers.dev'):
    sites = sites or json.loads((ROOT / 'sites.json').read_text(encoding='utf-8'))
    text = (ROOT / 'ipad' / 'template.js').read_text(encoding='utf-8')
    for name, value in (('__SITES__', json.dumps(sites, indent=2)), ('__TWOFOLD__', json.dumps(twofold)),
                        ('__ANSWER_JS__', ANSWER_JS)):
        text = text.replace(name, value)
    return text


if __name__ == '__main__':
    OUTPUT.write_text(build(), encoding='utf-8')
    print('Built', OUTPUT)
