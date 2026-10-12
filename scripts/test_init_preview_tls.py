import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import init_preview_tls
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.x509.oid import ExtendedKeyUsageOID


class PreviewCertificateTests(unittest.TestCase):
    def test_host_ca_defaults_cannot_corrupt_server_certificate(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            machine_config = root / "machine.cnf"
            machine_config.write_text(
                "[req]\ndistinguished_name=subject\nx509_extensions=v3_ca\n"
                "[subject]\n[v3_ca]\nbasicConstraints=critical,CA:TRUE\n"
            )
            with (
                patch.object(init_preview_tls, "ROOT", root),
                patch("sys.argv", ["init_preview_tls.py", "--host", "47.94.123.202"]),
                patch.dict(os.environ, {"OPENSSL_CONF": str(machine_config)}),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                init_preview_tls.main()
                cert_bytes = (root / ".secrets/tls.crt").read_bytes()
                certificate = x509.load_pem_x509_certificate(cert_bytes)
                # Accessing extensions rejects any duplicate OID, unlike older OpenSSL.
                self.assertFalse(
                    certificate.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
                )
                usages = certificate.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
                self.assertIn(ExtendedKeyUsageOID.SERVER_AUTH, usages)
                sans = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName)
                self.assertIn(
                    "47.94.123.202",
                    [str(ip) for ip in sans.value.get_values_for_type(x509.IPAddress)],
                )
                key = serialization.load_pem_private_key(
                    (root / ".secrets/tls.key").read_bytes(), password=None
                )
                self.assertTrue(
                    key.public_key().public_numbers() == certificate.public_key().public_numbers()
                )
                certificate.public_key().verify(
                    certificate.signature,
                    certificate.tbs_certificate_bytes,
                    padding.PKCS1v15(),
                    certificate.signature_hash_algorithm,
                )
                init_preview_tls.main()
                self.assertEqual(cert_bytes, (root / ".secrets/tls.crt").read_bytes())


if __name__ == "__main__":
    unittest.main()
