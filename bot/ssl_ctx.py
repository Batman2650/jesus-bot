"""Shared SSL context using certifi's CA bundle.

On some minimal Linux hosts the system CA bundle is missing/outdated, which
makes every aiohttp/aiogram request fail with:
    SSLCertVerificationError: unable to get local issuer certificate
Using certifi (a dependency of aiohttp) fixes it without touching the OS.
"""
import ssl

try:
    import certifi
except Exception:  # pragma: no cover
    certifi = None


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
