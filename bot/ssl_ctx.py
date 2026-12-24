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
