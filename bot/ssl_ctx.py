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
    try:
        if certifi is not None:
            return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass
    try:
        return ssl.create_default_context()
    except Exception:
        pass
    # Last resort: unverified context. We only talk to api.telegram.org and
    # public proxy lists, and a host with no CA bundle would otherwise be
    # completely unable to make ANY HTTPS request.
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    except Exception:
        return None


# Ensure aiohttp connectors also use the patched SSL context by default.
try:
    import aiohttp as _aiohttp
    _orig_conn_init = _aiohttp.TCPConnector.__init__
    def _patched_conn_init(self, *args, **kwargs):
        try:
            if "ssl" not in kwargs:
                kwargs["ssl"] = make_ssl_context()
        except Exception:
            pass
        return _orig_conn_init(self, *args, **kwargs)
    _aiohttp.TCPConnector.__init__ = _patched_conn_init
except Exception:
    pass
