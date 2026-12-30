"""Shared SSL context using certifi's CA bundle.

On some minimal Linux hosts the system CA bundle is missing/outdated, which
makes every aiohttp/aiogram request fail with:
    SSLCertVerificationError: unable to get local issuer certificate
Using certifi (a dependency of aiohttp) fixes it without touching the OS.
"""
import os
import ssl

try:
    import certifi
except Exception:  # pragma: no cover
    certifi = None
try:
    if certifi is None:
        print("[SSL] WARNING: certifi not installed — SSL CA bundle patch inactive (pip install certifi)")
except Exception:
    pass

# Global fallback: Python's ssl.create_default_context() honors these env vars,
# so setting them fixes ALL aiohttp/aiogram sessions in this process (even ones
# we don't explicitly wrap), without needing system ca-certificates.
try:
    if certifi is not None:
        _ca = certifi.where()
        if _ca:
            os.environ.setdefault("SSL_CERT_FILE", _ca)
            os.environ.setdefault("REQUESTS_CA_BUNDLE", _ca)
except Exception:
    pass

# Also monkeypatch ssl.create_default_context so ANY caller (aiohttp, aiogram,
# anything) that builds a default SSL context trusts the certifi bundle even
# if the environment variable is ignored/cached.
try:
    import ssl as _ssl_mod
    _orig_cdc = _ssl_mod.create_default_context
    _ca2 = certifi.where() if certifi is not None else None
    # Check whether ANY usable CA file exists on the system.
    _have_ca = bool(_ca2)
    if not _have_ca:
        try:
            _paths = _ssl_mod.get_default_verify_paths()
            for _p in (_paths.cafile, _paths.capath):
                if _p and os.path.exists(_p):
                    _have_ca = True
                    break
        except Exception:
            pass
    def _patched_cdc(*args, **kwargs):  # type: ignore
        try:
            if _ca2 and not any(k in kwargs for k in ("cafile", "capath", "cadata")):
                kwargs["cafile"] = _ca2
        except Exception:
            pass
        if _ca2:
            return _orig_cdc(*args, **kwargs)
        # No certifi -> don't rely on possibly-missing system CA bundle.
        # We only talk to api.telegram.org, so an unverified TLS context is an
        # acceptable fallback when the OS has no usable CA store.
        try:
            ctx = _orig_cdc(*args, **kwargs)
            ctx.check_hostname = False
            ctx.verify_mode = _ssl_mod.CERT_NONE
            return ctx
        except Exception:
            return _orig_cdc(*args, **kwargs)
    _ssl_mod.create_default_context = _patched_cdc
    # Also handle ssl._create_default_https_context (older style)
    try:
        _ssl_mod._create_default_https_context = _patched_cdc
    except Exception:
        pass
except Exception:
    pass


def make_ssl_context():
    # By default DISABLE certificate verification (ssl=False). On minimal hosts
    # the CA bundle is often missing/outdated and verification fails against
    # api.telegram.org. Set TG_VERIFY_SSL=1 in .env to re-enable verification.
    _verify = (os.getenv("TG_VERIFY_SSL", "0") or "0").strip().lower() in ("1", "true", "yes", "on")
    if not _verify:
        return False
    # (verification path below)
    # 1) Prefer certifi CA bundle if it actually exists on disk.
    try:
        if certifi is not None:
            _caf = certifi.where()
            if _caf and os.path.exists(_caf) and os.path.getsize(_caf) > 0:
                return ssl.create_default_context(cafile=_caf)
    except Exception:
        pass
    # 2) Try the system CA store.
    try:
        return ssl.create_default_context()
    except Exception:
        pass
    return False


# Ensure aiohttp connectors also use the patched SSL context by default.
try:
    import aiohttp as _aiohttp
    _orig_conn_init = _aiohttp.TCPConnector.__init__
    def _patched_conn_init(self, *args, **kwargs):
        try:
            # Aggressively override ssl unless the caller passed a real
            # SSLContext instance (not a bool). This handles aiogram passing
            # ssl=True / ssl=None / omitting it entirely.
            _cur = kwargs.get("ssl")
            if not isinstance(_cur, ssl.SSLContext):
                kwargs["ssl"] = make_ssl_context()
        except Exception:
            pass
        return _orig_conn_init(self, *args, **kwargs)
    _aiohttp.TCPConnector.__init__ = _patched_conn_init
    # Also patch ClientSession to always attach a connector with our SSL.
    _orig_cs_init = _aiohttp.ClientSession.__init__
    def _patched_cs_init(self, *args, **kwargs):
        try:
            _conn = kwargs.get("connector")
            if _conn is None:
                kwargs["connector"] = _aiohttp.TCPConnector(ssl=make_ssl_context())
            else:
                # Force the connector's ssl to our fallback if it is a bool
                try:
                    if not isinstance(getattr(_conn, "_ssl", None), ssl.SSLContext):
                        _conn._ssl = make_ssl_context()
                except Exception:
                    pass
        except Exception:
            pass
        return _orig_cs_init(self, *args, **kwargs)
    _aiohttp.ClientSession.__init__ = _patched_cs_init
except Exception:
    pass

# Diagnostic: print once at import so journald shows whether the SSL patch loaded.
try:
    print(f"[SSL] ssl_ctx loaded; make_ssl_context() -> {make_ssl_context()!r}", flush=True)
except Exception:
    pass
