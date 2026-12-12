"""HTTPS trust for homebase's outgoing requests on Windows.

Python on Windows trusts every certificate in the Windows "ROOT" and "CA"
stores. The CA store is a cache of intermediates Windows has seen, and it
keeps expired ones: a stale "ISRG Root X2 by ISRG Root X1" (expired
2025-09-15) makes OpenSSL build Let's Encrypt chains through it and fail
with "certificate has expired" (CoinGecko, for one), while Windows itself
just skips it. So: load both stores but leave out anything past its end date.

install() puts that context behind urllib.request.urlopen for the whole
process. On other systems it does nothing.
"""
import datetime
import os
import ssl
import urllib.request

SERVER_AUTH = "1.3.6.1.5.5.7.3.1"


def _tlv(b, i):
    """(tag, start of value, end of value) of the DER element at b[i]."""
    tag, n = b[i], b[i + 1]
    i += 2
    if n & 0x80:
        k = n & 0x7F
        n = int.from_bytes(b[i:i + k], "big")
        i += k
    return tag, i, i + n


def not_after(der):
    """A certificate's expiry as an aware datetime, or None if it can't be read."""
    try:
        _, i, _ = _tlv(der, 0)            # Certificate
        _, i, _ = _tlv(der, i)            # TBSCertificate
        if der[i] == 0xA0:                # [0] version
            i = _tlv(der, i)[2]
        for _ in range(3):                # serial, signature algorithm, issuer
            i = _tlv(der, i)[2]
        _, i, _ = _tlv(der, i)            # Validity
        i = _tlv(der, i)[2]               # notBefore
        tag, s, e = _tlv(der, i)          # notAfter
        text = der[s:e].decode("ascii")
        fmt = "%y%m%d%H%M%SZ" if tag == 0x17 else "%Y%m%d%H%M%SZ"   # UTCTime or GeneralizedTime
        return datetime.datetime.strptime(text, fmt).replace(tzinfo=datetime.timezone.utc)
    except (IndexError, ValueError, UnicodeDecodeError):
        return None


def context():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)   # verifies the certificate and the host name
    now = datetime.datetime.now(datetime.timezone.utc)
    loaded = 0
    for store in ("ROOT", "CA"):
        for der, enc, trust in ssl.enum_certificates(store):
            if enc != "x509_asn" or not (trust is True or SERVER_AUTH in trust):
                continue
            end = not_after(der)
            if end is not None and end < now:
                continue
            try:
                ctx.load_verify_locations(cadata=der)
                loaded += 1
            except ssl.SSLError:
                pass
    if not loaded:   # never leave homebase with no trust at all
        return ssl.create_default_context()
    return ctx


def install():
    if os.name != "nt":
        return
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=context())))
