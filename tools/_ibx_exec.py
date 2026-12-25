import os, sys, json, shutil, sqlite3, urllib.request, urllib.error

MID = os.getenv('INSTABOX_MACHINE_ID') or 'm_agrjqnqf72cguo4uhhzrads2om'

def load_cookies():
    home = os.path.expanduser('~')
    db = os.path.join(home, 'AppData', 'Roaming', 'Mozilla', 'Firefox', 'Profiles', '6khg0ct9.default-release', 'cookies.sqlite')
    tmp = db + '.ibx.tmp'
    shutil.copy(db, tmp)
    con = sqlite3.connect(tmp)
    rows = list(con.execute("select host, name, value from moz_cookies where host like '%instabox%'"))
    con.close()
    os.remove(tmp)
    by_host = {}
    for host, name, value in rows:
        by_host.setdefault(host, {})[name] = value
    parts = []
    for h, kv in by_host.items():
        if h == 'api.instabox.sh' or (h.startswith('.') and ('api.instabox.sh' == h[1:] or 'api.instabox.sh'.endswith(h))):
            for k, v in kv.items():
                parts.append(f'{k}={v}')
    return '; '.join(parts)

def api(path, method='GET', body=None, cookie=None, csrf=None, timeout=180):
    url = 'https://api.instabox.sh' + path
    h = {'Accept': 'application/json', 'User-Agent': 'instabox-npm/0.8.847'}
    if cookie:
        h['Cookie'] = cookie
    if csrf:
        h['X-Instabox-CSRF'] = csrf
        h['Origin'] = 'https://dashboard.instabox.sh'
        h['Referer'] = 'https://dashboard.instabox.sh/'
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h['Content-Type'] = 'application/json'
    r = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, resp.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', 'replace')
    except Exception as e:
        return 0, f'{type(e).__name__}: {e}'

cmd = ' '.join(sys.argv[1:]) if len(sys.argv) > 1 else 'echo NO_CMD'
cookie = load_cookies()
st_me, me_raw = api('/v1/me', cookie=cookie)
csrf = json.loads(me_raw).get('csrfToken') if st_me == 200 else None
st, out = api(f'/v1/machines/{MID}/exec', method='POST', body={'cmd': cmd}, cookie=cookie, csrf=csrf, timeout=180)
print('HTTP', st)
try:
    d = json.loads(out)
    print('EXIT', d.get('exitCode'))
    if d.get('stdout'):
        print(d['stdout'])
    if d.get('stderr'):
        print('---STDERR---')
        print(d['stderr'][:1500])
except Exception as e:
    print('ERR', e, out[:1500])
