"""The desktop sidecar's PyInstaller entry must call freeze_support first."""

from __future__ import annotations

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_build_uses_sidecar_entry():
    script = (ROOT / "desktop" / "build-sidecar.sh").read_text()
    assert "PyInstaller desktop/bpp-server.spec" in script
    spec = (ROOT / "desktop" / "bpp-server.spec").read_text()
    assert '[str(DESKTOP / "sidecar_entry.py")]' in spec
    assert "cli.py" not in spec


def test_freeze_support_runs_before_bpp_import():
    tree = ast.parse((ROOT / "desktop" / "sidecar_entry.py").read_text())
    main_block = next(
        n for n in tree.body if isinstance(n, ast.If) and "__main__" in ast.unparse(n.test)
    )
    calls = [ast.unparse(s) for s in main_block.body]
    freeze = next(i for i, c in enumerate(calls) if "freeze_support()" in c)
    bpp_import = next(i for i, c in enumerate(calls) if "from bpp" in c)
    assert freeze < bpp_import, calls
    top_imports = [ast.unparse(n) for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert not any("bpp" in i for i in top_imports), top_imports


def _entry():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "sidecar_entry_under_test", ROOT / "desktop" / "sidecar_entry.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_certificates_are_set_before_bpp_is_imported():
    """bpp reads the model registry over https as it starts."""
    tree = ast.parse((ROOT / "desktop" / "sidecar_entry.py").read_text())
    main_block = next(
        n for n in tree.body if isinstance(n, ast.If) and "__main__" in ast.unparse(n.test)
    )
    calls = [ast.unparse(s) for s in main_block.body]
    certs = next(i for i, c in enumerate(calls) if "use_bundled_certificates()" in c)
    bpp_import = next(i for i, c in enumerate(calls) if "from bpp" in c)
    assert certs < bpp_import, calls


def test_the_app_verifies_https_against_the_bundle_it_ships():
    import os
    import ssl

    import certifi

    environ: dict[str, str] = {}
    assert _entry().use_bundled_certificates(environ) == certifi.where()
    assert environ == {"SSL_CERT_FILE": certifi.where()}
    assert os.path.isfile(environ["SSL_CERT_FILE"])
    # the file is one Python can load as a set of trusted certificates
    context = ssl.create_default_context(cafile=environ["SSL_CERT_FILE"])
    assert context.cert_store_stats()["x509_ca"] > 50


def test_a_certificate_setting_of_the_users_own_is_kept():
    """A company proxy's certificate must keep working."""
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
        environ = {name: "/company/proxy-ca"}
        assert _entry().use_bundled_certificates(environ) is None, name
        assert environ == {name: "/company/proxy-ca"}, name


def test_certifi_is_bundled_and_checked_before_the_build():
    spec = (ROOT / "desktop" / "bpp-server.spec").read_text()
    assert '"certifi",' in spec
    script = (ROOT / "desktop" / "build-sidecar.sh").read_text()
    assert "import certifi" in script, "the build must fail without certifi"


def test_the_release_check_fails_a_server_that_cannot_verify_https():
    workflow = (ROOT / ".github" / "workflows" / "release-desktop.yml").read_text()
    assert "CERTIFICATE_VERIFY_FAILED" in workflow
