"""Root certificates given to yt-dlp (mat.core.trust). No sockets: antivirus may re-sign even localhost."""

from __future__ import annotations

import ssl
import sys
from pathlib import Path

import certifi
import pytest

from mat.core import downloader as dl
from mat.core import errors, trust

TLS = Path(__file__).parent / "fixtures" / "tls"  # throwaway keys made for these tests
ROOT_PEM = (TLS / "root.pem").read_text("ascii")
ROOT_DER = ssl.PEM_cert_to_DER_cert(ROOT_PEM)
CERTIFI_COUNT = certifi.contents().count("BEGIN CERTIFICATE")
SERVER_AUTH = "1.3.6.1.5.5.7.3.1"


@pytest.fixture
def stores(monkeypatch: pytest.MonkeyPatch) -> dict[str, list]:
    """Fake Windows stores (empty at first: a fresh machine)."""
    content: dict[str, list] = {}
    monkeypatch.setattr(ssl, "enum_certificates", lambda name: content.get(name, []), raising=False)
    monkeypatch.delenv(trust.ENV_VAR, raising=False)
    return content


def handshake(server: str, bundle: str, folder: Path, host: str = "localhost") -> None:
    """TLS handshake in memory, the client set up like yt-dlp with no-certifi and SSL_CERT_FILE."""
    ca = folder / "t.pem"
    ca.write_text(bundle, "ascii")
    cctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    cctx.load_verify_locations(cafile=str(ca))
    assert cctx.check_hostname and cctx.verify_mode == ssl.CERT_REQUIRED
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.load_cert_chain(TLS / f"{server}.pem")
    a, b = ssl.MemoryBIO(), ssl.MemoryBIO()
    client, srv = cctx.wrap_bio(a, b, server_hostname=host), sctx.wrap_bio(b, a, server_side=True)
    for _ in range(4):
        for side in (client, srv):
            try:
                side.do_handshake()
            except ssl.SSLWantReadError:
                pass
    assert client.version()


def test_root_only_in_certifi_works_on_a_fresh_machine(stores, tmp_path, monkeypatch) -> None:
    with pytest.raises(ssl.SSLCertVerificationError):
        handshake("good", trust.bundle_pem(), tmp_path)
    monkeypatch.setattr(certifi, "contents", lambda: ROOT_PEM)
    handshake("good", trust.bundle_pem(), tmp_path)


def test_root_only_in_windows_works(stores, tmp_path) -> None:
    stores["ROOT"] = [(ROOT_DER, "x509_asn", {SERVER_AUTH})]
    pem = trust.bundle_pem()
    assert pem.count("BEGIN CERTIFICATE") == CERTIFI_COUNT + 1  # added to certifi, not instead of it
    handshake("good", pem, tmp_path)


@pytest.mark.parametrize("server", ["self_signed", "wrong_host"])
def test_bad_certificates_are_still_rejected(stores, tmp_path, server: str) -> None:
    stores["ROOT"] = [(ROOT_DER, "x509_asn", True)]
    with pytest.raises(ssl.SSLCertVerificationError):
        handshake(server, trust.bundle_pem(), tmp_path)


def test_only_trusted_server_roots_are_exported(stores, monkeypatch) -> None:
    other = ssl.PEM_cert_to_DER_cert((TLS / "self_signed.pem").read_text("ascii").partition("-----END PRIVATE KEY-----\n")[2])
    stores["ROOT"] = [
        (ROOT_DER, "x509_asn", {"1.3.6.1.5.5.7.3.4"}),  # e-mail only
        (other, "pkcs_7_asn", True),
        (b"damaged", "x509_asn", True),  # one bad entry must not spoil the file
    ]
    stores["CA"] = [(other, "x509_asn", True)]  # intermediates are not roots
    assert trust.bundle_pem().count("BEGIN CERTIFICATE") == CERTIFI_COUNT
    stores["ROOT"] = [(ROOT_DER, "x509_asn", True), (ROOT_DER, "x509_asn", True)]
    assert trust.bundle_pem().count("BEGIN CERTIFICATE") == CERTIFI_COUNT + 1
    stores["Disallowed"] = [(ROOT_DER, "x509_asn", True)]
    assert trust.bundle_pem().count("BEGIN CERTIFICATE") == CERTIFI_COUNT
    monkeypatch.setattr(certifi, "contents", lambda: ROOT_PEM)  # Disallowed also wins over certifi
    assert trust.bundle_pem() == ""


def test_unreadable_sources_leave_the_other_one(stores, tmp_path, monkeypatch) -> None:
    def denied(name: str) -> list:
        raise PermissionError(name)

    monkeypatch.setattr(ssl, "enum_certificates", denied, raising=False)
    assert trust.bundle_pem().count("BEGIN CERTIFICATE") == CERTIFI_COUNT
    monkeypatch.setattr(ssl, "enum_certificates", lambda n: [(ROOT_DER, "x509_asn", True)] if n == "ROOT" else [],
                        raising=False)

    def missing() -> str:
        raise OSError("no cacert.pem")

    monkeypatch.setattr(certifi, "contents", missing)
    handshake("good", trust.bundle_pem(), tmp_path)


def test_ssl_cert_file_of_the_user_is_kept(stores, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(trust.ENV_VAR, str(TLS / "root.pem"))
    handshake("good", trust.bundle_pem(), tmp_path)
    monkeypatch.setenv(trust.ENV_VAR, str(tmp_path / "gone.pem"))
    assert trust.bundle_pem().count("BEGIN CERTIFICATE") == CERTIFI_COUNT


# ---- how the child process gets it ----------------------------------------------------------------

CHILD = "import os,sys;p=os.environ.get('SSL_CERT_FILE','');print(p);print(os.path.isfile(p));print(os.getcwd())"


def child(**kw) -> list[str]:
    return dl.run_engine([sys.executable, "-c", CHILD], 60, **kw).stdout.decode("utf-8", "replace").split("\r\n")


def test_every_process_gets_its_own_copy(stores, tmp_path, monkeypatch) -> None:
    # bare file name: curl_cffi cannot open a path with letters outside the ANSI code page
    monkeypatch.setenv("MAT_DATA_DIR", str(tmp_path / "Nguyễn 日本"))
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")
    runs = [child(ca_bundle=True) for _ in range(2)]
    assert [r[:2] for r in runs] == [["ca.pem", "True"]] * 2
    assert runs[0][2] != runs[1][2] and "Nguyễn" in runs[0][2]
    assert not any(Path(r[2]).exists() for r in runs)  # deleted with the process
    assert child()[:2] == ["", "False"]  # ffmpeg, deno...: untouched


def test_without_a_bundle_yt_dlp_still_starts(stores, monkeypatch) -> None:
    monkeypatch.setattr(trust, "bundle_pem", lambda: "")
    assert child(ca_bundle=True)[:2] == ["", "False"]


def test_no_certifi_is_dropped_without_a_bundle(stores, tmp_path, monkeypatch) -> None:
    """A fresh PC may lack public roots in its store: yt-dlp must then use its own list, as in 1.0.2."""
    seen: list[tuple[list[str], dict]] = []

    class Popen:
        def __init__(self, args: list[str], **kw) -> None:
            seen.append((args, kw))
            raise OSError("stop here")

    command = dl.build_probe_args("https://a.b/c", False, ytdlp=Path("y.exe"), deno=Path("d.exe"))
    monkeypatch.setattr(dl.subprocess, "Popen", Popen)

    def start() -> tuple[list[str], dict]:
        with pytest.raises(OSError):
            dl.ProcessTree(command, ca_bundle=True)
        return seen[-1]

    args, kw = start()
    assert args == command and kw["env"][trust.ENV_VAR] == "ca.pem"
    monkeypatch.setattr(trust, "BUNDLE_NAME", "no/such/folder/ca.pem")  # cannot be written
    args, kw = start()
    assert args == [command[0], *command[3:]] and "no-certifi" not in args
    assert trust.ENV_VAR not in kw["env"] and kw["cwd"] is None
    monkeypatch.setattr(dl, "_private_tmp", lambda: None)  # not even a folder for it
    assert "no-certifi" not in start()[0]


def test_nothing_is_left_when_the_engine_cannot_start(stores, tmp_path) -> None:
    bad = tmp_path / "bad.exe"
    bad.write_text("not a program")
    with pytest.raises(OSError):
        dl.run_engine([str(bad)], 5, ca_bundle=True)
    assert not list(dl.paths.temp_dir().glob("proc-*"))


def test_probe_and_download_ask_for_the_bundle(tmp_path, monkeypatch) -> None:
    seen: list[tuple[list[str], dict]] = []

    class Tree:
        def __init__(self, args: list[str], **kw) -> None:
            seen.append((args, kw))
            raise OSError("stop here")

    monkeypatch.setattr(dl, "ProcessTree", Tree)
    monkeypatch.setattr(dl.engines, "find", lambda name: Path("eng") / f"{name}.exe")  # relative (MAT_BIN_DIR)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(dl.DownloadError):
        dl.probe("https://a.b/c")
    with pytest.raises(dl.DownloadError):
        dl.probe("https://a.b/c", playlist=True)
    dl.DownloadJob("x", dl.DownloadOptions(url="https://a.b/c", output_dir=Path("out"), ticket="plain")).run()
    assert len(seen) == 3
    for args, kw in seen:
        assert kw["ca_bundle"] is True and args[1:3] == ["--compat-options", "no-certifi"]
        assert Path(args[0]).is_absolute()  # the child runs in another folder
        assert not any("no-check-cert" in a for a in args)
    args = seen[-1][0]
    assert args[args.index("-P") + 1] == str(tmp_path / "out")


@pytest.mark.parametrize("line", [
    "ERROR: [youtube] x: Unable to download API page: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
    "unable to get local issuer certificate (_ssl.c:1087) (caused by CertificateVerifyError('...'))",
    "ERROR: [TikTok] 1: Unable to download webpage: Failed to perform, curl: (60) SSL certificate OpenSSL verify "
    "result: unable to get local issuer certificate (20). See https://curl.se/libcurl/c/libcurl-errors.html",
])
def test_certificate_error_has_its_own_message(line: str) -> None:
    assert errors.classify_ytdlp_error(line) == errors.CERTIFICATE
    assert errors.classify_ytdlp_error("ERROR: x: Unable to download webpage: timed out") == errors.NETWORK


def test_certificate_text_names_the_usual_cause(resources: Path) -> None:
    import json

    for lang, words in (("en", ("antivirus", "company")), ("vi", ("diệt virus", "công ty"))):
        text = json.loads((resources / "i18n" / f"{lang}.json").read_text("utf-8"))[errors.CERTIFICATE]
        assert all(w in text for w in (*words, "HTTPS"))
