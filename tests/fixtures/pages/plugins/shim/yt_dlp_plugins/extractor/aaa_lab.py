"""Only for the tests of the page plugin: another DNS, one address of this computer that counts as public, and ways
to break the engine on purpose. Settings come from the variable ``PAGE_LAB`` (JSON). Not part of the app."""

import json
import os
import socket
import subprocess
import sys

from yt_dlp.extractor.common import InfoExtractor
from yt_dlp_plugins.extractor import _mat_guard, _mat_read

LAB = json.loads(os.environ.get('PAGE_LAB') or '{}')
ASKED = {}
_real_getaddrinfo, _real_public = socket.getaddrinfo, _mat_guard.public_address


def _getaddrinfo(host, port, *args, **kwargs):
    name = host.decode() if isinstance(host, bytes) else host
    ASKED[name] = ASKED.get(name, 0) + 1
    answers = LAB.get('dns', {}).get(name)
    if answers is None:
        if name and name.endswith('.test'):
            raise socket.gaierror(11001, 'getaddrinfo failed')
        return _real_getaddrinfo(host, port, *args, **kwargs)
    if isinstance(answers[0], list):  # another answer each time
        answers = answers[min(ASKED[name], len(answers)) - 1]
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (a, int(port or 0))) for a in answers]


socket.getaddrinfo = _getaddrinfo
_mat_guard.public_address = lambda text: text in LAB.get('public', ()) or _real_public(text)

if LAB.get('no_hook'):  # as if a new version did not call it any more
    _mat_guard.Guard.hook = classmethod(lambda cls, event, args: None)
if LAB.get('no_mpd_function'):
    del InfoExtractor._parse_mpd_periods


def _try(name, action):
    try:
        print('LAB', name, 'ran', action(), file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print('LAB', name, type(exc).__name__, str(exc)[:200], file=sys.stderr)


def _impersonate():
    from yt_dlp.networking import Request
    from yt_dlp.networking.impersonate import ImpersonateTarget
    return DOWNLOADERS[-1].urlopen(Request(LAB['impersonate'], extensions={'impersonate': ImpersonateTarget('chrome')})).status


def _parse_page(*args):
    """What some other part of yt-dlp might do while a page is read."""
    if DOWNLOADERS and not ASKED.get('done'):
        ASKED['done'] = 1
        for name, words in LAB.get('run', {}).items():
            _try(name, lambda words=words: subprocess.run(words, capture_output=True, timeout=20).returncode)
        if LAB.get('impersonate'):
            _try('impersonate', _impersonate)
    return _real_parse_page(*args)


def _set_downloader(self, downloader):
    DOWNLOADERS.append(downloader)
    return _real_set_downloader(self, downloader)


if LAB.get('run') or LAB.get('impersonate'):
    DOWNLOADERS = []
    _real_parse_page, _mat_read.parse_page = _mat_read.parse_page, _parse_page
    _real_set_downloader, InfoExtractor.set_downloader = InfoExtractor.set_downloader, _set_downloader
if LAB.get('show_dns'):
    import atexit
    atexit.register(lambda: print('LAB DNS', json.dumps(ASKED), file=sys.stderr))
