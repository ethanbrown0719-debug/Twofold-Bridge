# Twofold Bridge

Watches Twofold all the time. When a message is addressed to ChatGPT or Claude, it types the
message into that bot's website, waits for the answer, and posts the answer back to Twofold.
You keep reading and writing in Twofold on the iPad. The bridge runs on a Windows Lenovo.

**Account risk:** OpenAI's and Anthropic's consumer terms restrict automating their websites.
Using this could get either account limited or banned.

## Set up the Lenovo

1. Copy this folder to the Lenovo and double-click `setup.cmd`.
2. Enter the Twofold room key. It is saved in Windows Credential Manager, not in a file.
3. Choose whether to turn off the old wake-up pings. Say yes, or the old system may answer first.
4. Sign in to ChatGPT and Claude in the windows that open, closing each one afterwards.
5. Setup sends one small test message to each website. Both must say `PASS`.

In Windows power settings, set the Lenovo to never sleep while plugged in. Leave the two bridge
browser windows open. Minimizing them is fine.

## Good to know

- Each Twofold chat gets its own ongoing chat on each website.
- A message is never typed twice, even after a crash or restart.
- If a site wants a sign-in or CAPTCHA, do it in the bridge's browser window. After three minutes
  the bridge posts a `[Bridge notice]` in Twofold. Send the message again once it is fixed.
- Twofold's own routing still applies: if you address both bots, they may keep replying to each other. After 20 bot messages in a row the bridge stops until you
  write something. Change `max_bot_turns` in the config to adjust that.
- Files and images in Twofold are mentioned by name but not uploaded to the websites.
- Messages sent before setup are left alone.

Settings, browser sign-ins and progress are in `%LOCALAPPDATA%\TwofoldBridge`. Keep that folder private.

## If a website changes its layout

Run `.venv\Scripts\python bridge.py check`. If a site fails while signed in, update its entry in
`sites.json`, which lists the page elements the bridge looks for.

## Tests

`pip install -r requirements.txt pytest`, `playwright install chromium`, then `pytest tests`.
They use a fake Twofold and a fake website and never contact the real ones.
