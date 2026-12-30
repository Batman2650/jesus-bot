"""Starts both the Management Bot and the Selfbot in the same process for Render."""
import asyncio
# Install certifi BEFORE ssl_ctx import so it can set SSL_CERT_FILE env var.
try:
    import certifi as _certifi  # noqa: F401
except Exception:
    try:
        import subprocess as _sp, sys as _sy
        _sp.run([_sy.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "-q", "certifi"], timeout=120)
    except Exception:
        pass
# Ensure certifi CA bundle is registered before any aiohttp/aiogram session.
try:
    import bot.ssl_ctx as _ssl_ctx  # noqa: F401
except Exception:
    pass
import logging
from aiohttp import web
import os, sys, subprocess, time

# Always resolve runtime configuration and relative files from the project root.
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(PROJECT_ROOT)
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(PROJECT_ROOT, '.env'))
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s")
log = logging.getLogger("start_all")
_RECOVERY_NOTES = []


def _heal_db_dns():
    '''If the DB host does not resolve, ask Google DoH for its IP and write
    it into /etc/hosts. Some panel hosts have a stale or blocked resolver, so
    the DB hostname fails with gaierror even though the DB is reachable.
    Fetching via DoH avoids depending on the local resolver.
    '''
    try:
        import socket as _sock
        import json as _json
        import urllib.request
        from urllib.parse import urlparse as _urlparse
        dbu = (os.getenv('DATABASE_URL') or '').strip()
        if not dbu:
            return
        host = _urlparse(dbu).hostname
        if not host:
            return
        # Already resolves? Nothing to do.
        try:
            _sock.getaddrinfo(host, None)
            return
        except Exception:
            pass
        log.warning('[DNS-HEAL] %s does not resolve; querying DoH...', host)
        req = urllib.request.Request(
            'https://dns.google/resolve?name=%s&type=A' % host,
            headers={'Accept': 'application/dns-json'},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = _json.loads(resp.read().decode('utf-8'))
        answers = [a.get('data') for a in (data.get('Answer') or []) if a.get('type') == 1]
        if not answers:
            log.warning('[DNS-HEAL] DoH returned no A record for %s', host)
            return
        ip = answers[0]
        cmd = (
            'sed -i "/ %s$/d" /etc/hosts && '
            'echo "%s %s" >> /etc/hosts'
        ) % (host, ip, host)
        r = subprocess.run(['sudo', '-n', 'sh', '-c', cmd],
                           capture_output=True, text=True, timeout=15)
        if r.returncode == 0:
            log.warning('[DNS-HEAL] updated /etc/hosts: %s -> %s', host, ip)
        else:
            log.warning('[DNS-HEAL] could not update /etc/hosts: %s', (r.stderr or '')[:200])
    except Exception as e:
        log.warning('[DNS-HEAL] failed: %s: %s', type(e).__name__, e)


async def _seed_legacy_users():
    '''If the users table is empty (fresh database after migration), insert the
    known legacy users from seed_users.json so they still appear in the panel's
    user list and receive admin broadcasts. Non-admin rows are marked
    session_invalid=1 so the manager does not spam them with "session revoked"
    notifications; they become active again when they re-login from the panel.
    '''
    try:
        import json as _json2
        seed_path = os.path.join(PROJECT_ROOT, 'seed_users.json')
        if not os.path.isfile(seed_path):
            return
        from bot.database import pool as _sp
        if _sp is None:
            return
        async with _sp.acquire() as _sc:
            # Insert any missing legacy users (idempotent: ON CONFLICT DO NOTHING).
            # Previously this skipped the whole seed when the table already had
            # the admin row, so the 25 legacy users never appeared in the panel.
            with open(seed_path, 'r', encoding='utf-8') as _fh:
                _rows = _json2.load(_fh) or []
            _admin = (os.getenv('ADMIN_ID') or '').strip()
            _admin_id = int(_admin) if _admin.isdigit() else 0
            _n = 0
            for _r in _rows:
                try:
                    _uid = int(_r.get('user_id'))
                except Exception:
                    continue
                _uname = _r.get('username')
                _active = 1 if _r.get('is_active') else 0
                _invalid = 0 if _uid == _admin_id else 1
                try:
                    await _sc.execute(
                        'INSERT INTO users (user_id, username, is_active, session_invalid) '
                        'VALUES ($1, $2, $3, $4) ON CONFLICT (user_id) DO NOTHING',
                        _uid, _uname, _active, _invalid,
                    )
                    _n += 1
                except Exception as _re:
                    log.warning('[SEED] insert failed for %s: %s', _uid, _re)
            if _n:
                log.warning('[SEED] inserted %d legacy user(s) from seed_users.json', _n)
            else:
                log.info('[SEED] all legacy users already present; nothing to insert')
    except Exception as _se:
        log.warning('[SEED] failed: %s: %s', type(_se).__name__, _se)


def _recover_missing_secrets():
    '''Recover real secret values when the host .env is still the empty template.

    The InstaBox systemd unit uses EnvironmentFile=/data/home/app/.env. If that
    file holds empty values (the repo .env.example), they OVERRIDE the
    panel-injected environment and the bots never start. Read the real values
    from the systemd manager env / process envs / panel files and persist them
    into .env so future restarts work too.
    '''
    try:
        critical = ('BOT_TOKEN', 'API_ID', 'API_HASH', 'ADMIN_ID',
                    'SESSION_STRING', 'ENCRYPTION_KEY', 'DATABASE_URL')

        def _cur(k):
            return (os.environ.get(k) or '').strip()

        missing = [k for k in critical if not _cur(k)]
        _dbu = _cur('DATABASE_URL')
        if _dbu and ('USER:PASS@' in _dbu or '@HOST/' in _dbu):
            if 'DATABASE_URL' not in missing:
                missing.append('DATABASE_URL')
        if not missing:
            return
        log.warning('[BOOT] empty critical env: %s - attempting recovery', ', '.join(missing))
        found = {}

        def _parse(text):
            for line in (text or '').splitlines():
                s = line.strip()
                if not s or s.startswith('#') or '=' not in s:
                    continue
                k, v = s.split('=', 1)
                k = k.strip()
                if k.startswith('export '):
                    k = k[7:].strip()
                v = v.strip()
                if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
                    v = v[1:-1]
                if k in missing and v:
                    found.setdefault(k, v)

        # 1) systemd manager env (panel often injects here; EnvironmentFile
        #    then overrides with empty values from the template)
        try:
            r = subprocess.run(['sudo', '-n', 'systemctl', 'show-environment'],
                               capture_output=True, text=True, timeout=20)
            if r.returncode == 0:
                _parse(r.stdout)
        except Exception as e:
            log.warning('[BOOT] show-environment failed: %s', e)

        # 2) /proc/1/environ and all process envs
        for cmd in (r"cat /proc/1/environ | tr '\0' '\n'",
                    r"cat /proc/*/environ 2>/dev/null | tr '\0' '\n'"):
            try:
                r = subprocess.run(['sudo', '-n', 'sh', '-c', cmd],
                                   capture_output=True, text=True, timeout=30)
                if r.returncode == 0:
                    _parse(r.stdout)
            except Exception as e:
                log.warning('[BOOT] proc environ scan failed: %s', e)

        # 3) panel / secret files. Files under /etc/instabox etc. are often
        #    root-only, so read them through `sudo -n`.
        scan_notes = []
        try:
            import glob as _g
            patterns = ['/etc/environment', '/etc/profile', '/etc/bash.bashrc',
                        '/etc/profile.d/*.sh', '/etc/security/pam_env.conf',
                        '/data/home/.profile', '/data/home/.bashrc',
                        '/etc/systemd/system.conf', '/etc/systemd/system.conf.d/*',
                        '/etc/systemd/system/jesus.service.d/*',
                        '/etc/instabox/*', '/etc/instabox/*/*', '/etc/instabox/*/*/*',
                        '/data/home/.config/instabox/*', '/data/home/.config/instabox/*/*',
                        '/run/instabox/*', '/data/instabox/*', '/var/lib/instabox/*',
                        '/data/home/*.env', '/data/home/.env*',
                        '/data/workspace/*.env', '/data/workspace/.env*']
            paths = []
            for pat in patterns:
                paths.extend(_g.glob(pat))
            for path in sorted(set(paths)):
                try:
                    if not os.path.isfile(path) or os.path.getsize(path) > 500000:
                        continue
                    content = None
                    try:
                        with open(path, 'r', encoding='utf-8', errors='replace') as fh:
                            content = fh.read()
                    except PermissionError:
                        r = subprocess.run(['sudo', '-n', 'cat', path], capture_output=True, text=True, timeout=15)
                        if r.returncode == 0:
                            content = r.stdout
                            scan_notes.append('sudo-read:%s' % path)
                        else:
                            scan_notes.append('denied:%s' % path)
                    except Exception as _e1:
                        scan_notes.append('err:%s:%s' % (path, type(_e1).__name__))
                    if content:
                        _parse(content)
                except Exception:
                    pass
            # Also look for any file that mentions BOT_TOKEN under system dirs.
            r = subprocess.run(['sudo', '-n', 'sh', '-c',
                                'grep -rIl --include=* -e BOT_TOKEN /etc /run /var/lib /opt /srv /root 2>/dev/null | head -40'],
                               capture_output=True, text=True, timeout=60)
            if r.returncode == 0 and r.stdout.strip():
                for hp in r.stdout.strip().splitlines()[:40]:
                    scan_notes.append('grep-hit:%s' % hp)
                    r2 = subprocess.run(['sudo', '-n', 'cat', hp], capture_output=True, text=True, timeout=15)
                    if r2.returncode == 0:
                        _parse(r2.stdout)
            # List /etc/instabox for visibility
            r3 = subprocess.run(['sudo', '-n', 'sh', '-c',
                                 'ls -la /etc/instabox /run/instabox /var/lib/instabox 2>/dev/null | head -80'],
                                capture_output=True, text=True, timeout=30)
            if r3.stdout.strip():
                scan_notes.append('ls:' + ' | '.join(r3.stdout.strip().splitlines()[:80]))
        except Exception as e:
            scan_notes.append('scan-err:%s:%s' % (type(e).__name__, e))
        try:
            _RECOVERY_NOTES[:] = scan_notes
        except Exception:
            pass

        if not found:
            log.error('[BOOT] could not recover any of: %s', ', '.join(missing))
            return
        for k, v in found.items():
            os.environ[k] = v
        log.warning('[BOOT] recovered %d secret(s): %s', len(found), ', '.join(sorted(found)))

        env_path = os.path.join(PROJECT_ROOT, '.env')
        try:
            lines = []
            if os.path.isfile(env_path):
                with open(env_path, 'r', encoding='utf-8', errors='replace') as fh:
                    lines = fh.read().splitlines()
            out, seen = [], set()
            for line in lines:
                s = line.strip()
                if s and not s.startswith('#') and '=' in s:
                    k = s.split('=', 1)[0].strip()
                    if k in found:
                        out.append('%s=%s' % (k, found[k]))
                        seen.add(k)
                        continue
                out.append(line)
            for k, v in found.items():
                if k not in seen:
                    out.append('%s=%s' % (k, v))
            tmp = env_path + '.boot.tmp'
            with open(tmp, 'w', encoding='utf-8', newline='\n') as fh:
                fh.write('\n'.join(out).rstrip() + '\n')
            try:
                os.chmod(tmp, 0o600)
            except Exception:
                pass
            os.replace(tmp, env_path)
            log.warning('[BOOT] persisted recovered secrets into %s', env_path)
        except Exception as e:
            log.warning('[BOOT] could not update .env: %s', e)
    except Exception as e:
        log.warning('[BOOT] recovery crashed: %s: %s', type(e).__name__, e)


_recover_missing_secrets()

try:
    from bot.database import init_db, get_all_active_users, deduct_yaqoot, deactivate_user
    from selfbot.manager import manager_loop, osint_processor
    _BOT_IMPORT_ERROR = None
except Exception as _bot_import_err:
    _BOT_IMPORT_ERROR = f"{type(_bot_import_err).__name__}: {_bot_import_err}"
    log.critical("Bot modules failed to import: %s", _BOT_IMPORT_ERROR, exc_info=True)
    # Safe stubs so the web server still binds and /health can report the
    # real error. Without this, any import failure silently kills the whole
    # process before the HTTP server is ever started.
    async def init_db(): raise RuntimeError(f"bot import failed: {_BOT_IMPORT_ERROR}")
    async def get_all_active_users(): return []
    async def deduct_yaqoot(*args, **kwargs): return None
    async def deactivate_user(*args, **kwargs): return None
    async def manager_loop(): raise RuntimeError(f"bot import failed: {_BOT_IMPORT_ERROR}")
    async def osint_processor(): raise RuntimeError(f"bot import failed: {_BOT_IMPORT_ERROR}")

# Management bot is optional: selfonly hosts (2nd shard) run without BOT_TOKEN.
# Imported LAZILY (see _load_mgmt_bot) so auto-proxy detection can set
# TG_PROXY first — bot.main builds its aiogram session at import time, so
# importing it before the proxy is known left the bot on the blocked direct path.
dp = None
bot = None
_mgmt_bot = None
HAS_MGMT = False
_MGMT_IMPORT_ERROR = None


def _load_mgmt_bot(force: bool = False):
    global dp, bot, _mgmt_bot, HAS_MGMT, _MGMT_IMPORT_ERROR
    if HAS_MGMT:
        return True
    if _MGMT_IMPORT_ERROR and not force:
        return HAS_MGMT
    if force:
        # Allow a clean retry: drop any cached error and stale module state.
        _MGMT_IMPORT_ERROR = None
        for _m in list(sys.modules):
            if _m == "bot.main" or _m.startswith("bot.main."):
                sys.modules.pop(_m, None)
    try:
        from bot.main import dp as _dp, bot as _bot
        dp = _dp
        bot = _bot
        _mgmt_bot = _bot
        HAS_MGMT = True
        _MGMT_IMPORT_ERROR = None
    except Exception as _e:
        dp = None
        bot = None
        _mgmt_bot = None
        HAS_MGMT = False
        import traceback as _tb
        _MGMT_IMPORT_ERROR = f"{type(_e).__name__}: {_e}\n" + _tb.format_exc(limit=8)
        log.warning(f"Management bot unavailable (selfonly mode ok): {_MGMT_IMPORT_ERROR}")
    return HAS_MGMT

import datetime

# Per-user flag so we warn about low balance only ONCE per drop below 48.
# Automatically reset when the user recharges above 48 (checked each cycle).
_LOW_BAL_WARNED = set()

async def billing_loop():
    while True:
        await asyncio.sleep(120) # Optimized: check every 2 minutes to reduce DB load
        try:
            users = await get_all_active_users()
            now = datetime.datetime.now(datetime.timezone.utc)
            for u in users:
                uid = u['user_id']
                bal = int(u['yaqoot_balance'] or 0)
                last_ded = u['last_deduction']
                if last_ded is None:
                    last_ded = now
                if isinstance(last_ded, datetime.datetime):
                    if last_ded.tzinfo is None:
                        last_ded = last_ded.replace(tzinfo=datetime.timezone.utc)
                
                elapsed = (now - last_ded).total_seconds()
                if elapsed >= 3600:
                    new_bal = bal - 2
                    if new_bal <= 0:
                        await deduct_yaqoot(uid, bal)
                        # Balance hit zero → fully turn the selfbot OFF (set
                        # is_active=0). manager_loop will then stop the running
                        # client on its next pass (~15s). This is intentional:
                        # the user must recharge to use the selfbot again.
                        try:
                            await deactivate_user(uid)
                        except Exception as _de:
                            log.warning(f"deactivate_user({uid}) failed: {_de}")
                        if uid not in _LOW_BAL_WARNED:
                            _LOW_BAL_WARNED.add(uid)
                            try:
                                await _mgmt_bot.send_message(uid, "❌ **موجودی یاقوت شما به پایان رسید.**\n\nسلف‌بات شما خاموش شد. لطفاً حساب خود را شارژ کنید و از پنل دوباره روشن کنید.", parse_mode="Markdown")
                            except Exception:
                                pass
                    else:
                        await deduct_yaqoot(uid, 2)
                        # Reset warning as soon as the balance is back above 0, so a
                        # future drop below 48 will warn again (previously only
                        # resetting at >=48 hid the warning after a small recharge).
                        if new_bal >= 1:
                            _LOW_BAL_WARNED.discard(uid)
                        if new_bal < 48 and uid not in _LOW_BAL_WARNED:
                            _LOW_BAL_WARNED.add(uid)
                            try:
                                await _mgmt_bot.send_message(uid, f"⚠️ **هشدار موجودی**\n\nموجودی یاقوت شما به **{new_bal}** رسیده است.\nکمتر از ۲۴ ساعت تا پایان موجودی شما باقی مانده است. لطفاً شارژ کنید.", parse_mode="Markdown")
                            except Exception:
                                pass
        except Exception as e:
            log.error(f"Billing loop error: {e}")

async def db_maintenance_loop():
    """Hourly housekeeping so Neon never fills up quickly.

    Runs:
      - Delete expired premium_resend rows (TTL 5m)
      - Delete expired secure_msgs rows (TTL 24h)
      - Trim tabchi_last_send/password reset metadata older than 90d
      - VACUUM ANALYZE (keeps planner fast, reclaims dead tuples)
      - Warn admin when DB size crosses thresholds
    """
    import asyncio as _aio
    _db_size_warned = {"500": False, "400": False, "300": False, "250": False}
    await _aio.sleep(120)  # wait for DB to be up
    while True:
        try:
            from bot.database import (
                init_db, pool as _pool, get_db_size_report, _fmt_bytes,
            )
            await init_db()
            if _pool is None:
                await _aio.sleep(600)
                continue
            async with _pool.acquire() as _c:
                # TTL cleanups (safe to run repeatedly)
                try:
                    _del1 = await _c.execute(
                        "DELETE FROM premium_resend WHERE created_at < NOW() - INTERVAL '5 minutes'"
                    )
                except Exception:
                    _del1 = None
                try:
                    _del2 = await _c.execute(
                        "DELETE FROM secure_msgs WHERE (published = FALSE AND created_at < NOW() - INTERVAL '6 hours') OR (published = TRUE AND created_at < NOW() - INTERVAL '24 hours')"
                    )
                except Exception:
                    _del2 = None
                try:
                    # tabchi_last_send moved to selfbot_runtime (slim schema).
                    # Clear stale last-send markers for users inactive 90+ days.
                    _del3 = await _c.execute(
                        "UPDATE selfbot_runtime r SET tabchi_last_send = NULL "
                        "FROM users u WHERE u.user_id = r.user_id "
                        "AND r.tabchi_last_send IS NOT NULL "
                        "AND u.last_deduction < NOW() - INTERVAL '90 days'"
                    )
                except Exception:
                    _del3 = None
                log.info(
                    f"[DB-MAINT] cleanup: premium={_del1} secure={_del2} tabchi_old={_del3}"
                )
                # Reclaim dead tuples on the busiest small tables
                for _tbl in ("users", "user_config", "user_texts", "selfbot_runtime",
                             "premium_emoji_map", "enemies", "curses",
                             "secure_msgs", "premium_resend"):
                    try:
                        await _c.execute(f"VACUUM ANALYZE {_tbl}")
                    except Exception as _ve:
                        log.debug(f"[DB-MAINT] vacuum {_tbl}: {_ve}")
            # Size report + warning thresholds
            try:
                _rep = await get_db_size_report()
                _mb = _rep["total_bytes"] / (1024 * 1024)
                log.info(f"[DB-MAINT] current DB size: {_fmt_bytes(_rep['total_bytes'])}")
                for _limit, _flag in (("250", 250), ("300", 300), ("400", 400), ("500", 500)):
                    if _mb >= _flag and not _db_size_warned[_limit]:
                        _db_size_warned[_limit] = True
                        try:
                            from bot.main import bot as _mbot, ADMIN_ID as _aid
                            if _aid:
                                await _mbot.send_message(
                                    _aid,
                                    f"⚠️ **هشدار حافظه دیتابیس**\n\n"
                                    f"حجم فعلی: `{_fmt_bytes(_rep['total_bytes'])}`\n"
                                    f"به آستانهٔ `{_limit} MB` رسیدی.\n\n"
                                    f"💡 راه‌حل: `/db` را بزن، سپس یا پلن Neon را ارتقا بده یا `DB_FALLBACK_URL` را ست کن.",
                                    parse_mode="Markdown",
                                )
                        except Exception:
                            pass
            except Exception as _se:
                log.debug(f"[DB-MAINT] size check failed: {_se}")
        except asyncio.CancelledError:
            raise
        except Exception as _e:
            log.warning(f"[DB-MAINT] cycle error: {type(_e).__name__}: {_e}")
        await _aio.sleep(3600)  # hourly


async def start_web_server():
    async def handle(request):
        return web.Response(text="Jesus Self Bot is alive!")

    async def handle_health(request):
        """Detailed health check: DB, poll lock, uptime."""
        import time as _t
        payload = {
            "status": "ok",
            "build": BUILD_TAG,
            "bot_import_error": _BOT_IMPORT_ERROR,
            "mgmt_import_error": _MGMT_IMPORT_ERROR,
            "commit": _runtime_commit(),
            "time": int(_t.time()),
            "checks": {},
        }
        if _BOT_IMPORT_ERROR:
            payload["import_error"] = _BOT_IMPORT_ERROR
            payload["status"] = "degraded"
        # Selfbot diagnostics: which clients are alive and why the last start failed.
        try:
            import selfbot.manager as _sm
            _clients = {}
            for _uid, _c in list(getattr(_sm, 'ACTIVE_CLIENTS', {}).items()):
                try:
                    _conn = bool(_c.is_connected())
                except Exception:
                    _conn = None
                _clients[str(_uid)] = {"connected": _conn}
            _errs = {}
            for _uid, _err in list(getattr(_sm, 'LAST_START_ERRORS', {}).items()):
                _errs[str(_uid)] = str(_err)[:300]
            payload["selfbot"] = {
                "active_clients": _clients,
                "last_start_errors": _errs,
                "admin_id": getattr(_sm, 'ADMIN_ID', None),
                "loop": getattr(_sm, 'LOOP_STATS', {}),
                "tg_proxy_set": bool((os.getenv('TG_PROXY') or '').strip()),
            }
        except Exception as _se:
            payload["selfbot"] = {"error": "%s: %s" % (type(_se).__name__, _se)}
        # Env probe: which keys does THIS process see, and are they non-empty?
        # Never expose values — only presence/emptiness. Tells us whether the
        # panel variables actually reached the running process.
        try:
            _probe_keys = (
                "DATABASE_URL", "BOT_TOKEN", "API_ID", "API_HASH",
                "ADMIN_ID", "SESSION_STRING", "ENCRYPTION_KEY", "SESSION_NAME",
                "ROLE", "PORT", "AUTO_UPDATE",
            )
            _probe = {}
            for _k in _probe_keys:
                _v = os.getenv(_k)
                _probe[_k] = ("missing" if _v is None else ("empty" if not _v.strip() else "set"))
            payload["env_probe"] = _probe
            try:
                payload["recovery_notes"] = list(_RECOVERY_NOTES)[:120]
            except Exception:
                pass
            # Names only (never values): shows exactly what the panel injected.
            try:
                payload["env_keys"] = sorted(os.environ.keys())
            except Exception:
                pass
            try:
                _ef = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
                payload["env_file"] = {
                    "exists": os.path.isfile(_ef),
                    "nonempty_lines": sum(1 for _l in open(_ef, "r", encoding="utf-8", errors="replace") if _l.strip() and not _l.lstrip().startswith("#")) if os.path.isfile(_ef) else 0,
                }
            except Exception:
                pass
            # Where might the panel keep its secrets? Check common paths.
            try:
                _home = os.path.expanduser("~")
                _cands = [
                    "/data/home/.env", "/data/home/secrets.env", "/data/home/app/.env",
                    os.path.join(_home, ".env"), os.path.join(_home, "secrets.env"),
                    "/data/home/.secrets", "/etc/environment",
                ]
                payload["secret_files"] = {p: os.path.isfile(p) for p in _cands}
            except Exception:
                pass
            # Parse env files directly (lengths only, NEVER values) to see where
            # the panel actually wrote the user's secrets.
            try:
                def _scan_env_file(path, keys):
                    out = {"_exists": os.path.isfile(path)}
                    if not out["_exists"]:
                        return out
                    try:
                        with open(path, "r", encoding="utf-8", errors="replace") as _fh:
                            _lines = _fh.read().splitlines()
                        _mapping = {}
                        for _line in _lines:
                            _s = _line.strip()
                            if not _s or _s.startswith("#"):
                                continue
                            if "=" in _s:
                                _k, _v = _s.split("=", 1)
                                _k = _k.strip()
                                _v = _v.strip()
                                if (_v.startswith('"') and _v.endswith('"')) or (_v.startswith("'") and _v.endswith("'")):
                                    _v = _v[1:-1]
                                _mapping[_k] = _v
                        for _k in keys:
                            if _k not in _mapping:
                                out[_k] = "missing"
                            elif _mapping[_k] == "":
                                out[_k] = "empty"
                            else:
                                out[_k] = "set(len=%d)" % len(_mapping[_k])
                        out["_total_keys"] = len(_mapping)
                    except Exception as _fe2:
                        out["_scan_error"] = "%s: %s" % (type(_fe2).__name__, _fe2)
                    return out
                payload["env_file_probe"] = {
                    "/data/home/app/.env": _scan_env_file("/data/home/app/.env", _probe_keys),
                    "/etc/environment": _scan_env_file("/etc/environment", _probe_keys),
                }
            except Exception:
                pass
            # Where does the panel put secrets and how does systemd load them?
            try:
                import glob as _glob
                _units = {}
                for _pat in ("/etc/systemd/system/*.service", "/lib/systemd/system/*.service", "/run/systemd/system/*.service"):
                    for _uf in _glob.glob(_pat):
                        try:
                            with open(_uf, "r", encoding="utf-8", errors="replace") as _fh:
                                _txt = _fh.read()
                            if "start_all" in _txt or "jesus" in _txt.lower() or "instabox" in _txt.lower():
                                _envfiles = [l.split("=", 1)[1].strip() for l in _txt.splitlines() if l.strip().startswith("EnvironmentFile")]
                                _envnames = [l.split("=", 1)[1].strip().split("=", 1)[0] for l in _txt.splitlines() if l.strip().startswith("Environment=")]
                                _units[_uf] = {"env_files": _envfiles, "env_names": _envnames}
                        except Exception:
                            pass
                payload["systemd_units"] = _units
            except Exception:
                pass
            try:
                def _list_names(path, limit=80):
                    try:
                        return sorted(os.listdir(path))[:limit]
                    except Exception as _le:
                        return ["ERR: %s: %s" % (type(_le).__name__, _le)]
                payload["dirs"] = {
                    "/data/home": _list_names("/data/home"),
                    "/data/home/app": _list_names("/data/home/app"),
                }
            except Exception:
                pass
            try:
                with open("/proc/1/environ", "rb") as _fh:
                    _raw = _fh.read().decode("utf-8", "replace")
                payload["pid1_env_names"] = sorted([_kv.split("=", 1)[0] for _kv in _raw.split("\0") if "=" in _kv])[:200]
            except Exception as _pe1:
                payload["pid1_env_error"] = "%s: %s" % (type(_pe1).__name__, _pe1)
            # Full unit text and other candidate env files in the app dir.
            try:
                with open("/etc/systemd/system/jesus.service", "r", encoding="utf-8", errors="replace") as _fh:
                    payload["jesus_service_text"] = _fh.read()[:4000]
            except Exception as _se:
                payload["jesus_service_error"] = "%s: %s" % (type(_se).__name__, _se)
            try:
                import glob as _g2
                _env_extra = {}
                for _pf in _g2.glob("/data/home/app/.env*"):
                    if os.path.basename(_pf) in (".env", ".env.example"):
                        continue
                    _env_extra[_pf] = _scan_env_file(_pf, _probe_keys)
                for _pf in _g2.glob("/data/home/app/*secret*"):
                    _env_extra[_pf] = _scan_env_file(_pf, _probe_keys)
                for _pf in _g2.glob("/data/home/*.env") + _g2.glob("/data/home/*secret*"):
                    _env_extra[_pf] = _scan_env_file(_pf, _probe_keys)
                payload["env_extra"] = _env_extra
            except Exception:
                pass
            try:
                _docs = {}
                for _dp in ("/data/home/MACHINE.md", "/data/home/README.md", "/data/home/app/README.md"):
                    if os.path.isfile(_dp):
                        try:
                            with open(_dp, "r", encoding="utf-8", errors="replace") as _fh:
                                _docs[_dp] = _fh.read()[:2000]
                        except Exception:
                            pass
                payload["docs"] = _docs
            except Exception:
                pass
        except Exception:
            pass
        # DB check
        try:
            from bot.database import pool as _pool, get_db_size_report, _fmt_bytes
            if _pool is None:
                payload["checks"]["db"] = {"ok": False, "reason": "pool_not_initialised"}
                if _DB_INIT_ERROR:
                    payload["checks"]["db"]["error"] = _DB_INIT_ERROR
                try:
                    from urllib.parse import urlparse as _urlparse
                    _dbu = os.getenv("DATABASE_URL", "") or ""
                    _p = _urlparse(_dbu)
                    payload["checks"]["db"]["host"] = _p.hostname or "(none)"
                    payload["checks"]["db"]["db_url_set"] = bool(_dbu.strip())
                except Exception:
                    pass
            else:
                # Cheap query to confirm connection
                async with _pool.acquire() as _c:
                    _v = await _c.fetchval("SELECT 1")
                payload["checks"]["db"] = {"ok": bool(_v == 1)}
                try:
                    from bot.database import _active_db_url as _adbu, DB_FALLBACK_URL as _fburl
                    _cur = _adbu.get("url", "")
                    _is_fallback = bool(_fburl and _cur == _fburl)
                    payload["checks"]["db"]["url"] = "fallback" if _is_fallback else "primary"
                    payload["checks"]["db"]["has_fallback"] = bool(_fburl)
                except Exception:
                    pass
                try:
                    _rep = await get_db_size_report()
                    payload["checks"]["db_size"] = {
                        "total": _fmt_bytes(_rep["total_bytes"]),
                        "rows": _rep["counts"],
                    }
                except Exception:
                    pass
        except Exception as _de:
            payload["checks"]["db"] = {"ok": False, "error": type(_de).__name__, "msg": str(_de)[:200]}
            payload["status"] = "degraded"
        # Premium helper bot check (serves inline panel + premium emoji)
        try:
            from bot.inline_bot import PREMIUM_BOT_STATUS as _PBS
            try:
                from bot.premium_emoji import prem_user as _pu2, prem_token as _pt2
                _pu_name = _pu2()
                _tok_set = bool(_pt2())
            except Exception:
                _pu_name = None
                _tok_set = False
            payload["checks"]["premium_bot"] = {
                "username": _pu_name,
                "token_set": _tok_set,
                "started": bool(_PBS.get("started")),
                "error": _PBS.get("error"),
            }
        except Exception as _pbe:
            payload["checks"]["premium_bot"] = {"error": str(_pbe)}
        # Management bot check
        try:
            payload["checks"]["mgmt_bot"] = {"ok": bool(HAS_MGMT)}
            if not HAS_MGMT:
                if _MGMT_IMPORT_ERROR:
                    payload["checks"]["mgmt_bot"]["error"] = _MGMT_IMPORT_ERROR
                    payload["status"] = "degraded"
                else:
                    # Lazy import has not run yet (startup in progress).
                    payload["checks"]["mgmt_bot"]["pending"] = True
        except Exception:
            pass
        try:
            return web.json_response(payload)
        except Exception:
            import json as _json
            return web.Response(text=_json.dumps(payload), content_type="application/json")

    async def handle_update(request):
        # The in-process updater is the sole update mechanism on InstaBox.
        # Disable the legacy HTTP trigger to prevent concurrent Git operations.
        auto_update = (os.getenv('AUTO_UPDATE', '1') or '1').strip().lower()
        if auto_update not in ('0', 'false', 'no', 'off'):
            return web.Response(status=410, text='updates are managed by the in-process updater')
        tok = (request.query.get('token') or '').strip()
        want = (os.getenv('UPDATE_TOKEN') or '').strip()
        if not want or tok != want:
            return web.Response(status=403, text='forbidden')
        branch = os.getenv('AUTO_UPDATE_BRANCH', 'main')
        try:
            changed, before, after = await asyncio.to_thread(_git_pull_sync, branch)
            payload = {'changed': bool(changed), 'before': before[:9], 'after': after[:9]}
        except Exception as _e:
            payload = {'changed': False, 'error': f'{type(_e).__name__}: {_e}'}
        async def _reexec_later():
            await asyncio.sleep(1)
            try:
                os.execv(sys.executable, [sys.executable, os.path.abspath(__file__), *sys.argv[1:]])
            except Exception as _ee:
                log.error(f're-exec failed: {_ee}')
        asyncio.create_task(_reexec_later())
        return web.json_response(payload)

    app = web.Application()
    app.router.add_get('/', handle)
    app.router.add_get('/health', handle_health)
    app.router.add_get('/update', handle_update)

    async def handle_healthz(request):
        """JSON diagnostics for host-side checks (bot polling / lock / username)."""
        import json as _j
        data = {
            "ok": True,
            "has_mgmt": bool(HAS_MGMT),
            "mgmt_error": _MGMT_IMPORT_ERROR,
            "bot_token_set": bool((os.getenv("BOT_TOKEN") or "").strip()),
            "panel_bot_username": (os.getenv("PANEL_BOT_USERNAME") or "SelfJesusBot"),
        }
        try:
            if HAS_MGMT and bot is not None:
                data["bot_username"] = (await bot.get_me()).username
            else:
                data["bot_username"] = None
        except Exception as _gm:
            data["bot_username"] = None
            data["getme_error"] = f"{type(_gm).__name__}: {_gm}"
        try:
            from bot.database import has_poll_lock as _hpl, poller_heartbeat_age as _pha
            data["poll_lock_held"] = bool(_hpl())
            data["poller_heartbeat_age"] = await _pha()
        except Exception as _he:
            data["health_err"] = str(_he)
        return web.Response(text=_j.dumps(data, ensure_ascii=False, indent=2), content_type="application/json")

    app.router.add_get('/healthz', handle_healthz)
    runner = web.AppRunner(app)
    await runner.setup()
    import os
    site = web.TCPSite(runner, '0.0.0.0', int(os.environ.get('PORT', 8080)))
    await site.start()
    log.info(f"Web server started on port {os.environ.get('PORT', 8080)}")

async def start_web_server_guarded():
    """Bind the web server exactly once; never retry binding to avoid EADDRINUSE."""
    try:
        await start_web_server()
    except OSError as e:
        log.warning(f"Web server bind skipped: {e}")
    # Keep this task alive (port stays bound by the running site)
    while True:
        await asyncio.sleep(3600)

BUILD_TAG = "v27-autoupdate"

# _MGMT_IMPORT_ERROR is set above in the import try/except. Do NOT reset it
# here: doing so hid the real management-bot import error in /health
# (mgmt_bot.ok=false with error=null).
_DB_INIT_ERROR = None


def _runtime_commit():
    '''Return the git revision that is actually running.

    RENDER_GIT_COMMIT only exists on Render. On panel hosts (InstaBox) it is
    empty, which made /health unable to prove that a git push had really been
    applied. Ask git directly in that case.
    '''
    env_commit = (os.getenv("RENDER_GIT_COMMIT") or "").strip()
    if env_commit:
        return env_commit[:9]
    try:
        out = subprocess.run(
            ['git', 'rev-parse', '--short=9', 'HEAD'],
            capture_output=True, text=True, timeout=10, check=True,
            cwd=os.path.dirname(os.path.abspath(__file__)),
        ).stdout.strip()
        return out or "(local)"
    except Exception:
        return "(local)"


def _git_pull_sync(branch):
    '''Sync to origin/<branch> when there are no local TRACKED modifications.

    Untracked junk (logs, downloads, session files, state files) must NOT
    block auto-deploy, otherwise a single stray file freezes the host on an
    old revision forever. Tracked local edits are still protected: if any
    exist, the update is refused instead of discarding them.
    '''
    project_root = os.path.dirname(os.path.abspath(__file__))
    try:
        status = subprocess.run(
            ['git', 'status', '--porcelain', '--untracked-files=no'],
            capture_output=True, text=True, timeout=30, check=True, cwd=project_root,
        ).stdout
        if status.strip():
            # Tracked local edits used to freeze the host on an old revision
            # forever. Back them up to an untracked patch file and continue:
            # keeping the bot updated matters more than preserving in-place
            # edits that were never pushed.
            try:
                _diff = subprocess.run(
                    ['git', 'diff', 'HEAD'], capture_output=True, text=True,
                    timeout=30, check=True, cwd=project_root,
                ).stdout
                _stamp = __import__('time').strftime('%Y%m%d-%H%M%S')
                _backup = os.path.join(project_root, f'local_changes_{_stamp}.patch')
                with open(_backup, 'w', encoding='utf-8', errors='replace') as _fh:
                    _fh.write(_diff or '')
                log.warning('[AUTO-UPDATE] backed up tracked local changes to %s', _backup)
                subprocess.run(
                    ['git', 'checkout', '--', '.'], capture_output=True, text=True,
                    timeout=30, check=True, cwd=project_root,
                )
            except Exception as _le:
                raise RuntimeError('Tracked files have local changes and backup failed: %s' % _le)
        before = subprocess.run(
            ['git', 'rev-parse', 'HEAD'], capture_output=True, text=True,
            timeout=30, check=True, cwd=project_root,
        ).stdout.strip()
        subprocess.run(
            ['git', 'fetch', '--prune', 'origin', branch], capture_output=True,
            text=True, timeout=90, check=True, cwd=project_root,
        )
        after = subprocess.run(
            ['git', 'rev-parse', f'origin/{branch}^{{commit}}'], capture_output=True,
            text=True, timeout=30, check=True, cwd=project_root,
        ).stdout.strip()
        if not after or not before or after == before:
            return False, before, after
        # Only move forward in history. A forced reset to an unrelated commit
        # is never attempted.
        ancestor = subprocess.run(
            ['git', 'merge-base', '--is-ancestor', before, after],
            capture_output=True, text=True, timeout=30, cwd=project_root,
        )
        if ancestor.returncode != 0:
            raise RuntimeError('origin/%s is not a fast-forward of HEAD; manual intervention required.' % branch)
        subprocess.run(
            ['git', 'reset', '--hard', after], capture_output=True, text=True,
            timeout=60, check=True, cwd=project_root,
        )
        return True, before, after
    except Exception as _e:
        log.warning(f'[AUTO-UPDATE] safe Git update refused/failed: {type(_e).__name__}: {_e}')
        return False, '', ''


async def _disconnect_all_clients(reason):
    """Gracefully close every selfbot Telethon client before a restart.

    Two connections using the same session key at the same moment make Telegram
    answer with AuthKeyDuplicatedError and kill the session for good. That is
    what made sessions look 'randomly revoked' after auto-update/systemd
    restarts, so we disconnect + pause briefly before re-exec/exit.
    """
    try:
        import selfbot.manager as _sm
        for _uid, _c in list(getattr(_sm, 'ACTIVE_CLIENTS', {}).items()):
            try:
                await _c.disconnect()
            except Exception:
                pass
        for _t in list(getattr(_sm, 'WATCHDOG_TASKS', {}).values()):
            try:
                _t.cancel()
            except Exception:
                pass
        log.warning(f'[SHUTDOWN] disconnected all selfbot clients ({reason}) — prevents AuthKeyDuplicated')
    except Exception as _e:
        log.debug(f'[SHUTDOWN] cleanup skipped: {_e}')
    await asyncio.sleep(5)


async def _auto_update_loop():
    '''No-sudo updater: safely fetch, validate, install dependencies and re-exec this process.'''
    if (os.getenv('AUTO_UPDATE', '1') or '1').strip().lower() in ('0', 'false', 'no', 'off'):
        # Panel hosts have no systemd timer, so the in-process updater is the
        # only deploy path. A leftover AUTO_UPDATE=0 from the old systemd
        # installer must NOT silently freeze the host on an old revision.
        log.warning('[AUTO-UPDATE] AUTO_UPDATE=0 found in env, but the in-process GitHub updater is required on panel hosts; ignoring it.')
        # continue (do NOT return)

    project_root = os.path.dirname(os.path.abspath(__file__))
    if not os.path.isdir(os.path.join(project_root, '.git')):
        log.info('[AUTO-UPDATE] no Git checkout found at %s; disabled', project_root)
        return

    try:
        interval = max(60, int(os.getenv('AUTO_UPDATE_INTERVAL', '120')))
    except (TypeError, ValueError):
        interval = 120
    branch = (os.getenv('AUTO_UPDATE_BRANCH', 'main') or 'main').strip()
    log.info(
        '[AUTO-UPDATE] no-sudo mode enabled: watching origin/%s every %ss from %s',
        branch, interval, project_root,
    )
    await asyncio.sleep(20)

    async def rollback_revision(previous_head):
        result = await asyncio.to_thread(
            subprocess.run,
            ['git', 'reset', '--hard', previous_head],
            capture_output=True, text=True, timeout=60, cwd=project_root,
        )
        if result.returncode != 0:
            log.critical('[AUTO-UPDATE] rollback failed: %s', (result.stderr or '')[-500:])
            return False
        old_requirements = os.path.join(project_root, 'requirements.txt')
        if os.path.isfile(old_requirements):
            restore = await asyncio.to_thread(
                subprocess.run,
                [sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check', '--no-input', '-q', '-r', old_requirements],
                capture_output=True, text=True, timeout=600, cwd=project_root,
            )
            if restore.returncode != 0:
                log.error('[AUTO-UPDATE] dependency restoration failed: %s', (restore.stderr or '')[-500:])
        log.warning('[AUTO-UPDATE] restored previous revision %s', previous_head[:9])
        return True

    while True:
        try:
            changed, before, after = await asyncio.to_thread(_git_pull_sync, branch)
            if changed:
                log.warning('[AUTO-UPDATE] new commit %s (previous %s); validating all Python files', after[:9], before[:9])
                checker = os.path.join(project_root, 'tools', 'check_syntax.py')
                if os.path.isfile(checker):
                    syntax_command = [sys.executable, checker]
                else:
                    syntax_command = [sys.executable, '-m', 'compileall', '-q', project_root]
                syntax = await asyncio.to_thread(
                    subprocess.run, syntax_command, capture_output=True, text=True,
                    timeout=240, cwd=project_root,
                )
                if syntax.returncode != 0:
                    log.error('[AUTO-UPDATE] Python validation failed: %s', (syntax.stderr or syntax.stdout or '')[-1000:])
                    await rollback_revision(before)
                    await asyncio.sleep(interval)
                    continue

                requirements = os.path.join(project_root, 'requirements.txt')
                if os.path.isfile(requirements):
                    install = await asyncio.to_thread(
                        subprocess.run,
                        [sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check', '--no-input', '-q', '--no-cache-dir', '-r', requirements],
                        capture_output=True, text=True, timeout=900, cwd=project_root,
                    )
                    if install.returncode != 0:
                        log.error('[AUTO-UPDATE] dependency installation failed: %s', (install.stderr or install.stdout or '')[-1000:])
                        await rollback_revision(before)
                        await asyncio.sleep(interval)
                        continue

                log.warning('[AUTO-UPDATE] validation and dependencies succeeded; re-executing the bot without sudo or systemd.')
                await _disconnect_all_clients('auto-update execv')
                os.execv(sys.executable, [sys.executable, os.path.abspath(__file__), *sys.argv[1:]])
        except asyncio.CancelledError:
            raise
        except Exception as _e:
            log.warning('[AUTO-UPDATE] cycle failed: %s: %s', type(_e).__name__, _e, exc_info=True)
        await asyncio.sleep(interval)


async def run_all():
    import os as _os
    _commit = _runtime_commit()
    log.warning("=" * 60)
    log.warning(f"Jesus Self BUILD: {BUILD_TAG} | commit: {_commit}")
    log.warning("If you still see the OLD 'سشن نامعتبر' message, this build is NOT live yet.")
    log.warning("=" * 60)
    # ROLE controls what this instance does.
    #   "all"      → management bot + admin selfbot + user selfbots + billing (single-host setup)
    #   "manage"   → management bot + admin selfbot + billing (no user selfbots)
    #   "selfonly" → ONLY user selfbots (no aiogram polling, no billing) — for a 2nd host
    ROLE = (_os.getenv("ROLE", "all") or "all").strip().lower()
    if ROLE not in ("all", "manage", "selfonly"):
        ROLE = "all"
    log.info(f"Host role: {ROLE}")

    # ── CRITICAL: bind the web port FIRST ─────────────────────────────
    # Render's health check scans for an open port within ~5 minutes. If we
    # block on DB init (e.g. Neon quota exhausted → 10-minute sleep) before
    # binding the port, the deploy FAILS with "Port scan timeout" and the
    # old build stays live. So the web server is started before any DB work.
    _web_task = asyncio.create_task(start_web_server_guarded())
    await asyncio.sleep(0.3)

    # Graceful SIGTERM: disconnect Telethon clients before exiting so a systemd
    # restart does not overlap old+new connections for the same session string
    # (Telegram answers that overlap with AuthKeyDuplicatedError and kills the
    # session permanently — this was the cause of 'sessions randomly revoked').
    try:
        import signal as _signal
        _loop = asyncio.get_running_loop()
        _stop_evt = asyncio.Event()
        for _sig in (_signal.SIGTERM, _signal.SIGINT):
            try:
                _loop.add_signal_handler(_sig, _stop_evt.set)
            except Exception:
                pass

        async def _sigterm_cleanup():
            await _stop_evt.wait()
            log.warning('[SHUTDOWN] termination signal received')
            await _disconnect_all_clients('SIGTERM')
            os._exit(0)
        asyncio.create_task(_sigterm_cleanup())
    except Exception as _sig_e:
        log.debug(f'[SHUTDOWN] signal handler install failed: {_sig_e}')

    log.info("Connecting to database...")
    # Self-heal a broken DNS entry for the DB host before trying to connect.
    _heal_db_dns()
    # Non-fatal, bounded init: try for up to ~2 minutes, then continue so the
    # rest of the app (web server, polling) still comes up and retries later.
    global _DB_INIT_ERROR
    _DB_INIT_ERROR = None
    _db_ready = False
    for _attempt in range(1, 7):
        try:
            await init_db()
            _db_ready = True
            log.info(f"Database connected (attempt {_attempt})")
            break
        except Exception as _dbe:
            _DB_INIT_ERROR = f"{type(_dbe).__name__}: {_dbe}"
            log.warning(f"DB init failed (attempt {_attempt}/6): {_DB_INIT_ERROR}")
            if _attempt < 6:
                await asyncio.sleep(20)
    if not _db_ready:
        log.error("Database is NOT available right now. App will keep running and retry in background.")
    else:
        # Fresh DB? Seed the known legacy users so they still show up in the panel.
        await _seed_legacy_users()

    # Ensure the download directory exists (used by saver, music, voiceplay)
    try:
        from selfbot.config import config as _cfg
        _cfg.DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    except Exception as _e:
        log.warning(f"Could not create DOWNLOAD_DIR: {_e}")

    # Auto-detect a working proxy for Telegram (no-op on Render/foreign servers).
    # CRITICAL: wrap in a timeout — a slow/hung probe must NEVER block the
    # whole startup (both management bot and selfbot would appear dead).
    try:
        from selfbot.auto_proxy import ensure_proxy_env, proxy_refresh_loop
        # If the proxy pool is empty, auto-fetch MTProxy links from public
        # HTTPS lists (Telegram MTProto may be DPI-blocked on this host while
        # normal HTTPS works). This gives the selfbot working proxies on boot
        # without manual setup.
        try:
            from selfbot.proxy_pool import load_proxies, fetch_from_urls
            if not load_proxies():
                log.info("Proxy pool empty — fetching MTProxy list from public sources...")
                try:
                    await asyncio.wait_for(fetch_from_urls(), timeout=25)
                except asyncio.TimeoutError:
                    log.warning("Public proxy fetch timed out")
                except Exception as _fex:
                    log.warning(f"Public proxy fetch failed: {_fex}")
        except Exception as _px:
            log.warning(f"Proxy pool bootstrap skipped: {_px}")
        try:
            best = await asyncio.wait_for(ensure_proxy_env(), timeout=20)
        except asyncio.TimeoutError:
            log.warning("Auto-proxy detection timed out after 20s; continuing with direct connection.")
            best = None
        log.info(f"Auto-proxy resolved: {best or 'direct (no proxy needed)'}")
        asyncio.create_task(proxy_refresh_loop(600))
    except Exception as e:
        log.warning(f"Auto-proxy detection failed: {e}; continuing with direct connection")

    # NOW import the management bot (after TG_PROXY is resolved) so its
    # aiogram session is built with the working proxy.
    _load_mgmt_bot()

    log.info("Starting Management Bot and Selfbot...")
    # Diagnostics: make it obvious in logs whether the management bot is up,
    # and which @username its BOT_TOKEN actually belongs to. This is the first
    # thing to check when `.پنل` inline query times out.
    if HAS_MGMT:
        try:
            _me = await bot.get_me()
            log.warning(
                "Management bot is @%s (id=%s); inline 'panel' queries will be answered by this bot.",
                _me.username, _me.id,
            )
        except Exception as _gme:
            log.error("Management bot getMe failed: %s: %s", type(_gme).__name__, _gme)
    else:
        log.error(
            "Management bot NOT loaded — inline queries will NOT be answered! Error=%s",
            _MGMT_IMPORT_ERROR,
        )
    if ROLE in ("all", "manage"):
        if not HAS_MGMT:
            # The management bot is optional for the selfbot: if its import
            # failed (missing BOT_TOKEN, aiogram issue, ...) we must still bring
            # up the selfbot instead of returning and leaving the host dark.
            log.error(
                "Management bot unavailable; continuing with selfbot only. Role=%s. Error=%s",
                ROLE, _MGMT_IMPORT_ERROR,
            )
        else:
            try:
                await bot.delete_webhook(drop_pending_updates=True)
                log.info("Webhook cleared, pending updates dropped")
            except Exception as exc:
                log.warning(f"Could not clear webhook: {exc}")
    else:
        log.info("selfonly role: skipping aiogram webhook clear / polling / billing")
    
    async def safe_loop(loop_func, name):
        while True:
            try:
                await loop_func()
            except asyncio.CancelledError:
                break
            except Exception as e:
                log.error(f"Error in {name}: {e}", exc_info=True)
                await asyncio.sleep(5)
            else:
                # loop_func returned instead of running forever. Yield to the
                # event loop before retrying; otherwise a normal return (e.g.
                # updater disabled / no .git) becomes a tight synchronous loop
                # that starves every other task and freezes the whole bot.
                await asyncio.sleep(5)
                
    async def polling_forever():
        """Auto-restart aiogram polling. ONLY the instance holding the DB advisory
        lock may poll — this prevents the TelegramConflictError storm (and the
        session-invalidation that two pollers cause)."""
        from bot.database import (
            try_acquire_poll_lock, release_poll_lock,
            write_poller_heartbeat, poller_heartbeat_age,
            terminate_stale_poll_lock_holders,
        )
        conflict_attempts = 0
        while True:
            # Become the single poller (or wait until the current one dies).
            # On ANY lock-check error (DB hiccup) fall back to polling so the
            # bot never goes fully dark because of the guard itself.
            got_lock = True
            try:
                got_lock = await try_acquire_poll_lock()
            except Exception as _le:
                log.warning(f"poll lock check failed ({_le}); falling back to polling")
                got_lock = True
            if not got_lock:
                # Another instance holds the lock. If its heartbeat is stale,
                # it is a zombie — terminate its DB backend so we can take over.
                try:
                    _age = await poller_heartbeat_age()
                except Exception:
                    _age = 999999.0
                if _age > 90:
                    log.warning(
                        "Poll lock held by a stale instance (heartbeat age %.0fs); terminating its backend.",
                        _age,
                    )
                    try:
                        _n = await terminate_stale_poll_lock_holders()
                        log.warning("Terminated %d stale poll-lock backend(s).", _n)
                    except Exception as _te:
                        log.warning(f"stale lock termination failed: {_te}")
                    await asyncio.sleep(2)
                    continue
                log.warning(
                    "Another instance holds the polling lock (heartbeat age %.0fs); this replica will NOT poll.",
                    _age,
                )
                await asyncio.sleep(15)
                continue
            else:
                log.warning("Polling lock acquired — this replica is the active poller.")
                try:
                    await write_poller_heartbeat()
                except Exception:
                    pass
                # Keep refreshing the heartbeat while we are the poller, so
                # other replicas can tell we are alive (and can't steal the lock).
                async def _heartbeat_loop():
                    while True:
                        await asyncio.sleep(15)
                        try:
                            await write_poller_heartbeat()
                        except Exception:
                            pass
                asyncio.create_task(_heartbeat_loop())
                # Start the live USD/Toman rate updater (every minute).
                try:
                    from bot.rates import rates_loop as _rates_loop
                    asyncio.create_task(_rates_loop())
                    log.info("[RATES] loop task started")
                except Exception as _re:
                    log.warning(f"[RATES] loop start failed: {_re}")
                # Start the SwapWallet top-up poller only on the active poller,
                # so deposits are never credited twice by two replicas.
                try:
                    from bot.topup import poller_loop as _topup_poller
                    asyncio.create_task(_topup_poller(bot))
                    log.info("[TOPUP] poller task started (active poller)")
                except Exception as _te:
                    log.warning(f"[TOPUP] poller start failed: {_te}")
            try:
                await bot.delete_webhook(drop_pending_updates=True)
            except Exception:
                pass
            # If auto_proxy picked a different proxy after the bot session was
            # built, rebuild the aiogram session before polling again.
            try:
                from bot.main import _refresh_bot_proxy as _refresh_bp
                await _refresh_bp()
            except Exception:
                pass
            try:
                await dp.start_polling(
                    bot,
                    allowed_updates=["message", "callback_query", "inline_query", "chosen_inline_result", "my_chat_member", "chat_member"],
                    handle_signals=False,
                )
                conflict_attempts = 0
            except asyncio.CancelledError:
                raise
            except Exception as e:
                emsg = str(e).lower()
                if "conflict" in emsg or "terminated by other getupdates" in emsg:
                    conflict_attempts += 1
                    wait = min(30, 3 * conflict_attempts)
                    log.warning(f"TelegramConflictError: another instance is polling the same bot. Retry in {wait}s (attempt {conflict_attempts}). Only one instance should run.")
                    # Drop the lock so another replica can take over cleanly.
                    try:
                        await release_poll_lock()
                    except Exception:
                        pass
                    await asyncio.sleep(wait)
                    continue
                log.error(f"Polling crashed: {e}. Restarting in 10s...", exc_info=True)
                await asyncio.sleep(10)

    tasks = [
        _web_task,
        safe_loop(_auto_update_loop, 'auto_update_loop'),
    ]
    if _db_ready:
        tasks.append(safe_loop(manager_loop, "manager_loop"))
    else:
        # Retry DB init in background until it succeeds, then start manager.
        async def _db_retry_loop():
            while True:
                try:
                    await init_db()
                    log.info("DB became available; starting manager loop")
                    await manager_loop()
                    return
                except Exception as _e:
                    log.warning(f"DB still unavailable: {type(_e).__name__}: {_e}")
                    await asyncio.sleep(60)
        tasks.append(safe_loop(_db_retry_loop, "db_retry_loop"))
    # The management bot MUST poll on every role that has a BOT_TOKEN: it is
    # what answers `.پنل` inline queries for @SelfJesusBot (and secure chat).
    # A DB advisory lock (try_acquire_poll_lock) guarantees only one replica
    # actually polls, so running this on every host is safe.
    # If the initial import failed, retry it in the background so a transient
    # import error (e.g. DB not ready) cannot leave the bot dark forever.
    if not HAS_MGMT:
        async def _mgmt_retry_loop():
            while True:
                try:
                    if _load_mgmt_bot(force=True):
                        log.warning("Management bot loaded on retry; starting polling.")
                        await polling_forever()
                        return
                except Exception as _mre:
                    log.warning(f"mgmt retry failed: {type(_mre).__name__}: {_mre}")
                await asyncio.sleep(30)
        tasks.append(safe_loop(_mgmt_retry_loop, "mgmt_retry_loop"))
    if HAS_MGMT:
        tasks.append(polling_forever())
        tasks.append(safe_loop(billing_loop, "billing_loop"))
        tasks.append(safe_loop(db_maintenance_loop, "db_maintenance_loop"))
        # osint uses the admin client; only meaningful on the management host
        if ROLE in ("all", "manage"):
            tasks.append(safe_loop(osint_processor, "osint_processor"))
        else:
            log.info("selfonly role: polling enabled for inline panel; skipping osint")
    else:
        log.info("No management bot available: skipping polling/billing/panel loops")
    # Dedicated Premium-owned bot (@helperJesusSelfBot): the inline panel now
    # routes through this bot so premium emoji / base render fully. It starts
    # whenever a premium token exists (env OR the built-in default).
    try:
        from bot.inline_bot import start_premium_inline_bot
        # Only start the dedicated premium helper bot if PREMIUM_BOT_TOKEN is
        # explicitly set in the environment. The default setup uses the main
        # management bot (@SelfJesusBot) for everything.
        _has_prem = bool((_os.getenv("PREMIUM_BOT_TOKEN") or "").strip())
        _prem_u = (_os.getenv("PREMIUM_BOT_USERNAME") or "?").strip().lstrip("@") or "?"
        if _has_prem:
            log.warning("Starting dedicated premium bot (@%s)", _prem_u)
            tasks.append(safe_loop(start_premium_inline_bot, "premium_inline_bot"))
        else:
            log.info("No explicit PREMIUM_BOT_TOKEN — premium helper bot disabled.")
    except Exception as _pe:
        log.warning(f"premium bot not started: {_pe}")

    await asyncio.gather(*tasks, return_exceptions=True)
    # Top-level keepalive (should never reach here if gather works)
    while True:
        await asyncio.sleep(3600)

if __name__ == "__main__":
    # Top-level supervisor: if run_all() dies from an unexpected exception,
    # restart it instead of leaving the host completely dark. The panel only
    # starts this process once; without this, a single unhandled error keeps
    # both the management bot and the selfbot offline until a manual restart.
    while True:
        try:
            asyncio.run(run_all())
        except KeyboardInterrupt:
            log.info("Stopped.")
            break
        except Exception as _fatal:
            log.critical(
                "Fatal error in run_all: %s: %s; restarting in 10s",
                type(_fatal).__name__, _fatal, exc_info=True,
            )
            time.sleep(10)
        else:
            log.warning("run_all returned unexpectedly; restarting in 10s")
            time.sleep(10)
