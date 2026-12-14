"""PyInstaller entry point for the desktop app's bundled bpp server.

``multiprocessing.freeze_support()`` must run before anything else is
imported: in a frozen binary, multiprocessing's helper processes (the
resource tracker, spawned workers) re-execute this same executable, and
without it they fall through to bpp's CLI parser and crash.

The trusted certificates are set next, before bpp is imported. The
bundled Python looks for them where the Python that built the app keeps
its own (``/Library/Frameworks/Python.framework/...``), a folder a
user's Mac doesn't have, so every https request (model downloads, the
model registry, the update check) failed certificate verification. The
app ships certifi's bundle; ``SSL_CERT_FILE`` points Python at it, and
the server's worker processes inherit it. A certificate file or folder
the user has set themselves (a company proxy) is left alone.
"""

import multiprocessing
import os
import sys


def use_bundled_certificates(environ=os.environ):
    """Point https verification at the certifi bundle the app ships,
    unless the user chose their own. Returns the path set, or None."""
    if environ.get("SSL_CERT_FILE") or environ.get("SSL_CERT_DIR"):
        return None
    try:
        import certifi
    except ImportError:
        return None
    bundle = certifi.where()
    if not os.path.isfile(bundle):
        return None
    environ["SSL_CERT_FILE"] = bundle
    return bundle


if __name__ == "__main__":
    multiprocessing.freeze_support()
    use_bundled_certificates()

    from bpp.cli import main

    sys.exit(main())
