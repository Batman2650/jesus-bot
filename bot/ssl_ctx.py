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
    if certifi is not None:
        _ca2 = certifi.where()
        if _ca2:
            _orig_cdc = _ssl_mod.create_default_context
            def _patched_cdc(*args, **kwargs):  # type: ignore
                try:
                    if not any(k in kwargs for k in ("cafile", "capath", "cadata")):
                        kwargs["cafile"] = _ca2
                except Exception:
                    pass
                return _orig_cdc(*args, **kwargs)
            _ssl_mod.create_default_context = _patched_cdc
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
        return None
