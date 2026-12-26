"""Types into one chat website in a visible browser and reads the answer back.

There is deliberately no CAPTCHA solving or automation hiding here. If the site
asks for a sign-in or a check, the bridge waits for a person to do it.
"""
import time

ANSWER_JS = r"""([sel, ref]) => {
  const skip = 'button,svg,style,script,[aria-hidden="true"]' + (sel.ignore ? ',' + sel.ignore : '');
  const kids = n => [...n.childNodes].map(md).join('');
  function list(n, ordered) {
    let i = Number(n.getAttribute('start') || 1);
    return '\n' + [...n.children].map(li => (ordered ? (i++) + '. ' : '- ') +
      kids(li).trim().replace(/\n{2,}/g, '\n').replace(/\n/g, '\n   ')).join('\n') + '\n\n';
  }
  function table(n) {
    const rows = [...n.querySelectorAll('tr')].map(r => '| ' + [...r.children].map(c =>
      kids(c).trim().replace(/\|/g, '\\|').replace(/\n+/g, ' ')).join(' | ') + ' |');
    if (rows.length) rows.splice(1, 0, '|' + ' --- |'.repeat(n.querySelector('tr').children.length));
    return '\n\n' + rows.join('\n') + '\n\n';
  }
  function md(n) {
    if (n.nodeType === 3) return n.textContent.replace(/\s+/g, ' ');
    if (n.nodeType !== 1) return '';
    if (n.matches('.katex')) return '$' + (n.querySelector('annotation')?.textContent || n.textContent) + '$';
    if (n.matches(skip)) return '';
    const t = n.tagName;
    if (t === 'PRE') {
      const c = n.querySelector('code');
      const lang = (c?.className.match(/language-([\w+#-]+)/) || [])[1] || '';
      return '\n\n```' + lang + '\n' + (c ? c.textContent : n.innerText).replace(/\n$/, '') + '\n```\n\n';
    }
    if (t === 'CODE') return '`' + n.textContent + '`';
    if (t === 'BR') return '\n';
    if (t === 'HR') return '\n\n---\n\n';
    if (t === 'UL' || t === 'OL') return list(n, t === 'OL');
    if (t === 'TABLE') return table(n);
    if (/^H[1-6]$/.test(t)) return '\n\n' + '#'.repeat(+t[1]) + ' ' + kids(n).trim() + '\n\n';
    if (t === 'BLOCKQUOTE') return '\n\n' + kids(n).trim().replace(/^/gm, '> ') + '\n\n';
    const inner = kids(n);
    if ((t === 'STRONG' || t === 'B') && inner.trim()) return '**' + inner + '**';
    if ((t === 'EM' || t === 'I') && inner.trim()) return '*' + inner + '*';
    if (t === 'A' && /^https?:/.test(n.href) && inner.trim()) return '[' + inner.trim() + '](' + n.href + ')';
    if (t === 'P') return '\n\n' + inner.trim() + '\n\n';
    if (t === 'DIV' || t === 'SECTION') return '\n' + inner + '\n';
    return inner;
  }
  const asked = [...document.querySelectorAll(sel.user)].filter(e => e.textContent.includes(ref)).pop();
  if (!asked) return null;
  const all = [...document.querySelectorAll(sel.assistant)].filter(e =>
    (asked.compareDocumentPosition(e) & 4) && !e.parentElement.closest(sel.assistant));
  return all.map(e => kids(e).trim()).filter(Boolean).join('\n\n')
    .split(/(```[\s\S]*?```)/).map((p, i) => i % 2 ? p : p.replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n')).join('').trim();
}"""


class SiteProblem(Exception):
    """The website did not give an answer. The text is safe to show in Twofold."""


class Site:
    def __init__(self, page, spec, answer_timeout=1800, settle=4, silent=180):
        self.page, self.spec = page, spec
        self.answer_timeout, self.settle, self.silent = answer_timeout, settle, silent

    def visible(self, name):
        found = self.page.locator(self.spec[name])
        return any(found.nth(i).is_visible() for i in range(found.count()))

    def ready(self):
        # ChatGPT shows a working text box to signed-out visitors, so check both.
        return self.visible('composer') and not self.visible('signed_out')

    def wait_ready(self, seconds=30):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.ready():
                return True
            self.page.wait_for_timeout(500)
        return False

    def conversation_url(self):
        url = self.page.url.split('?')[0]
        return url if self.spec['conversation'] in url else None

    def open(self, url=None):
        """Open a conversation. Returns False if it is gone and a new one was opened."""
        self.page.goto(url or self.spec['home'], wait_until='domcontentloaded')
        if not self.wait_ready():
            raise SiteProblem('the website needs a sign-in, a CAPTCHA, or did not load')
        if not url:
            return False
        self.page.wait_for_timeout(1500)  # a deleted chat redirects shortly after loading
        if self.conversation_url() == url:
            return True
        self.page.goto(self.spec['home'], wait_until='domcontentloaded')
        if not self.wait_ready():
            raise SiteProblem('the website did not load a new chat')
        return False

    def answer(self, ref):
        """None: the prompt is not on the page. Otherwise the answer so far."""
        return self.page.evaluate(ANSWER_JS, [self.spec, ref])

    def submit(self, prompt, ref, before_send):
        box = self.page.locator(self.spec['composer']).first
        box.fill(prompt)
        self.page.wait_for_timeout(300)
        typed = box.evaluate('e => e.value ?? e.textContent')
        if ref not in typed:
            raise SiteProblem('the message could not be typed into the website')
        send = self.page.locator(self.spec['send']).first
        end = time.monotonic() + 15
        while not (send.count() and send.is_visible() and send.is_enabled()):
            if time.monotonic() > end:
                send = None
                break
            self.page.wait_for_timeout(250)
        before_send()
        send.click() if send else box.press('Enter')
        end = time.monotonic() + 30
        while time.monotonic() < end:
            if self.answer(ref) is not None:
                return
            self.page.wait_for_timeout(250)
        raise SiteProblem('the website did not confirm that the message was sent')

    def wait_answer(self, ref, tick):
        """Wait until the answer stops changing and the stop button is gone."""
        start = changed = active = time.monotonic()
        last = ''
        while True:
            tick()
            now = time.monotonic()
            text, busy = self.answer(ref) or '', self.visible('stop')
            if text != last:
                last, changed = text, now
            if busy or text:
                active = now
            if busy:
                changed = now
            if text and now - changed >= self.settle:
                return text
            if now - active > self.silent:
                raise SiteProblem('the website stopped without giving an answer (possibly a usage limit)')
            if now - start > self.answer_timeout:
                raise SiteProblem('the answer took too long')
            self.page.wait_for_timeout(700)
