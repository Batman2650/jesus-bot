"""Loaded automatically by Python at startup (before any app import).

Some hosts (e.g. minimal InstaBox images) have a broken/outdated system CA
bundle, causing every HTTPS request to api.telegram.org to fail with:
    SSLCertVerificationError: unable to get local issuer certificate

aiohttp caches its default SSL context at *import time*, so patching ssl
inside a later module (bot.ssl_ctx) is too late. sitecustomize runs first,
so setting SSL_CERT_FILE / REQUESTS_CA_BUNDLE and patching
ssl.create_default_context here fixes every session in the process.
"""
import os
import ssl

try:
    import certifi
    _ca = certifi.where()
    if _ca:
        os.environ.setdefault("SSL_CERT_FILE", _ca)
        os.environ.setdefault("REQUESTS_CA_BUNDLE", _ca)
except Exception:
    _ca = None

# Patch ssl.create_default_context so aiohttp's cached contexts trust certifi.
try:
    _orig_cdc = ssl.create_default_context

    def _patched_cdc(*args, **kwargs):
        try:
            if _ca and not any(k in kwargs for k in ("cafile", "capath", "cadata")):
                kwargs["cafile"] = _ca
        except Exception:
            pass
        return _orig_cdc(*args, **kwargs)

    ssl.create_default_context = _patched_cdc
    try:
        ssl._create_default_https_context = _patched_cdc
    except Exception:
        pass
except Exception:
    pass
