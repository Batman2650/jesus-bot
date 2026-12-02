import io
NL = chr(10)
p = 'selfbot/plugins/osint.py'
text = io.open(p, encoding='utf-8').read()
lines = text.split(NL)
start = None
for i in range(110, min(len(lines), 140)):
 if lines[i] == ' try:':
 start = i
 break
if start is None:
 print('MARKER_NOT_FOUND')
else:
 end = start
 while end < len(lines) and lines[end].strip() != '':
 end += 1
 fixed = [
 ' try:',
 ' await event.edit(body, parse_mode="html")',
 ' except Exception:',
 ' pass',
 ' try:',
 ' from bot.notify import notify',
 ' _me = await client.get_me()',
 ' await notify(client, body, user_id=_me.id, parse_mode="html")',
 ' except Exception:',
 ' pass',
 ]
 new_lines = lines[:start] + fixed + lines[end:]
 io.open(p, 'w', encoding='utf-8', newline=NL).write(NL.join(new_lines))
 print('FIXED start=', start, 'end=', end, 'total=', len(new_lines))
