"""TLS trust uses the OS certificate store (K7 / NetFree) — no network."""

import ssl

import truststore

import app  # noqa: F401  — importing the package injects the OS trust store


def test_importing_app_injects_os_trust_store():
    assert ssl.SSLContext is truststore.SSLContext


def test_verification_stays_on():
    ctx = ssl.create_default_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
