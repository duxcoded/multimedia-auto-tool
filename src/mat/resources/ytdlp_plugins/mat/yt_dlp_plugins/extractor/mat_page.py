"""yt-dlp plugin: the videos of a web page that yt-dlp has no extractor of its own for.

It answers only to links of its own scheme, which the app builds:

    matpick:<run>:scan:<page>          list the videos of the page
    matpick:<run>:get:<key>:<page>     find the video with this key again and hand it to yt-dlp
    matpick:<run>:own:<key>:<link>     a link that only a dedicated extractor of yt-dlp can read
    matpick:<run>:gen:<page>           the generic extractor of yt-dlp, inside the guard

with ``--extractor-args "matpage:run=<run>[;net=egress][;known=<ie>:<id>,...][;want=<mark>]"``. ``<run>`` is a new
random code for every process: a page that redirects to ``matpick:`` does not know it.

It does not run scripts of a page, does not undo hidden links and does not touch DRM.
Failures end with ``MATPICK <code>: ...``. ``_mat_guard`` watches the network, ``_mat_read`` reads what was downloaded.
"""

import base64
import functools
import hashlib
import http.cookiejar
import os
import re
import sys
import threading
import time
from urllib.parse import unquote, urljoin, urlsplit

from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.networking.exceptions import RequestError
from yt_dlp.utils import ExtractorError, parse_duration, sanitize_url

from . import _mat_guard as net
from . import _mat_read as rd
from ._mat_guard import Budget, Guard, ascii_host

DEADLINE, COLLECT, GENERIC, REQUEST_TIMEOUT = 30.0, 14.0, 60.0, 8.0  # seconds; COLLECT: pages and frames alone
LOOK = 10.0  # seconds of a scan for the look into the videos
GET_DEADLINE = 60.0  # of a download, up to the first segment: a long playlist takes its time
THREADS, MAX_REDIRECTS = 6, 5
WAITS = 0.5, 1.5  # seconds before another try, when the network or a server failed for a moment
MAX_PAGE, MAX_PLAYLIST, MAX_TOTAL = 3 * 1024 * 1024, 4 * 1024 * 1024, 64 * 1024 * 1024
MAX_LONG_PLAYLIST = 16 * 1024 * 1024  # at the download: 10 hours in pieces of 4 s, each link 1000 characters, are 9 MB
MAX_QUALITIES = 32 * 1024 * 1024  # playlists of one video; the best picture and its sound come in any case
MAX_FRAMES, MAX_DEPTH, MAX_CANDIDATES = 12, 2, 30
MAX_MATCHES = 200  # links compared with the extractors of yt-dlp
MAX_SCAN_REQUESTS, MAX_SCAN_PER_HOST = 120, 60
MAX_GET_REQUESTS, MAX_GET_PER_HOST = 40, 35  # 35: eight alike episodes, each with a sound of its own (web-02-security 16.11)
MAX_SOUNDS = 3  # sounds apart from the picture that go into a fingerprint; with more only the picture goes in
KEPT_FOR_QUALITIES = 3  # requests of a download that pages, frames and matching may not use
KEPT_FOR_PICTURES = 12  # requests of a scan that the look into the videos leaves
MAX_DASH_PIECES = 20_000  # segments of a manifest that is written out in a scan
MAX_NEAR, MAX_STREAMS = 8, 12  # videos read again at the download; qualities and sounds of one video
MAX_EMBEDS_READ, MAX_EMBED_STEPS, MAX_GENERIC_STEPS = 4, 2, 5
MAX_IMAGES, MAX_IMAGE, MAX_IMAGES_TOTAL = 8, 512 * 1024, 3 * 1024 * 1024
STILL_WAIT = 10  # seconds at most, to see whether a playlist without an end goes on
SAME_VIDEO = 2.0  # seconds that the sources of one video may differ in length
EXIT_AFTER = 3.0  # seconds between an error and the end of the process

_WANT_RE = re.compile(r'([0-9a-f]{12})-([0-9]{1,2})-([0-9]{0,12})')
_LINK_RE = re.compile(r'https?://', re.I)
_OF_THE_LINK = ('_type', 'url', 'id', 'extractor', 'extractor_key', 'ie_key')  # not handed on by "url_transparent"
_CODE_RE = re.compile(r'MATPICK ([a-z]+):')
_NEW_LINE_RE = re.compile(r'[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]+')
_NAMES = ('id', 'display_id', 'title', 'alt_title', 'series', 'episode', 'chapter', 'uploader', 'channel', 'artist', 'album', 'track')
_PICTURES = (b'\xff\xd8\xff', b'\x89PNG\r\n\x1a\n', b'GIF8')


# ---- DASH: for every extractor, not only this one --------------------------------------------


def _count_first(parse):
    @functools.wraps(parse)
    def wrapper(self, mpd_doc, *args, **kwargs):
        try:
            rd.mpd_segments(mpd_doc, parse_duration)
        except Exception as exc:  # noqa: BLE001 - a value that cannot be read is refused as well
            raise ExtractorError(f'MATPICK dash: {rd.clean(exc, 80)}', expected=True) from None
        return parse(self, mpd_doc, *args, **kwargs)
    wrapper.mat_counts = True
    return wrapper


def _dash_is_counted():
    return getattr(getattr(InfoExtractor, '_parse_mpd_periods', None), 'mat_counts', False)


if hasattr(InfoExtractor, '_parse_mpd_periods') and not _dash_is_counted():
    InfoExtractor._parse_mpd_periods = _count_first(InfoExtractor._parse_mpd_periods)


# ---- small things ----------------------------------------------------------------------------


def _text(raw):
    return raw.decode('utf-8', 'replace').lstrip('\ufeff \r\n\t')


class _DashTooLarge(ValueError):
    pass


# not trouble that passes: refused in here, or the limits of this file
_OWN_RE = re.compile(r'MATPICK |no requests left|too many redirects|already answered|too much data')
_NOBODY_RE = re.compile(r'getaddrinfo|resolve|name resolution|name or service|refused|10061', re.I)
_TUNNEL_RE = re.compile(r'Tunnel connection failed: 5[0-9][0-9]')


def _trouble(exc):
    """``busy`` (the server), ``net``, ``page`` (its certificate): may be better the next time. ``denied``: the server does
    not want to. Nothing: it is not there, or not allowed in here."""
    if not isinstance(exc, (RequestError, OSError)) or _OWN_RE.search(str(exc)):
        return ''
    status = getattr(exc, 'status', None)
    if isinstance(status, int):
        if status in (408, 425, 429) or status >= 500:
            return 'busy'
        return '' if status in (404, 410) or exc.response.headers.get('X-Egress-Refused') else 'denied'
    if 'Tunnel connection failed' in str(exc) and not _TUNNEL_RE.search(str(exc)):
        return ''
    return 'page' if 'certificate' in str(exc).lower() else 'net'


def _why_unread(result):
    if isinstance(result, rd.TooLong):
        return 'large'
    return 'slow' if result is None or _timed_out(result) else _trouble(result) or 'gone'


def _timed_out(exc):
    while exc is not None:
        if isinstance(exc, TimeoutError) or 'timed out' in str(exc):
            return True
        exc = getattr(exc, 'cause', None) or exc.__cause__
    return False


def _leave():
    """End the process soon after an error: a thread that hangs in a download would keep it alive."""
    def wait():
        time.sleep(EXIT_AFTER)
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except (OSError, ValueError, AttributeError):
                pass
        os._exit(1)
    threading.Thread(target=wait, daemon=True).start()


def _total_size(res):
    """Size of the file behind an answer, or ``None``."""
    m = re.search(r'/([0-9]{1,18})$', res.headers.get('Content-Range') or '')
    if m:
        return int(m.group(1))
    length = res.headers.get('Content-Length') or ''
    if res.status == 200 and not res.headers.get('Content-Encoding') and re.fullmatch(r'[0-9]{1,18}', length):
        return int(length)
    return None


def _largest(sizes):
    w, h = max(sizes or [(None, None)], key=lambda x: (x[0] or 0) * (x[1] or 0))
    return rd.number(w, 1, rd.MAX_SIDE, True), rd.number(h, 1, rd.MAX_SIDE, True)


def _origin(url):
    p = urlsplit(url)
    return f'{p.scheme}://{p.netloc.rpartition("@")[2]}/'


def _with_room(budget, videos):
    """The first ones of *videos* whose content can be looked at with the requests that are left: the two pieces of the
    picture of as many as can be, then their sounds while requests are left. One without room for its sounds is known by
    its picture alone, as one with too many sounds; a download tries both (P2-3)."""
    left, hosts = budget.total - budget.reserve - budget.used - KEPT_FOR_PICTURES, dict(budget.hosts)

    def fits(links):
        nonlocal left, hosts
        now = dict(hosts)
        for host in (ascii_host(urlsplit(link).hostname) for link in links):
            now[host] = now.get(host, 0) + 1
        if left < len(links) or any(host != budget.home and n > budget.per_host for host, n in now.items()):
            return False
        left, hosts = left - len(links), now
        return True

    out = [c for c in videos if fits([*{*c['pieces']['picture']}])]
    for c in out:
        pieces = c['pieces']
        sounds = [*{*pieces['sound']} - {*pieces['picture']}, *pieces['lists'] * 3]  # a list and two segments
        if sounds and not fits(sounds):
            c['pieces'] = {**pieces, 'sound': [], 'lists': []}
    return out


def _joined(base, links):
    """The whole links of what a playlist names, ``[]`` when one is damaged."""
    try:
        links = [urljoin(base, link) for link in links]
        return links if all(ascii_host(urlsplit(link).hostname) for link in links) else []
    except ValueError:
        return []


def _one_line_each(downloader):
    """The app reads the output of yt-dlp line by line. A name from a page that has a line break in it must not become a
    line of its own, whoever prints it."""
    for name in ('to_screen', 'to_stderr'):
        real = getattr(downloader, name)
        setattr(downloader, name, functools.wraps(real)(
            lambda message, *args, _real=real, **more: _real(_NEW_LINE_RE.sub(' ', str(message)), *args, **more)))


_ran = []


def _one_host_cookies():
    """A cookie without a dot before its domain goes to that host only, not to its sub-domains. Set on the class: the
    library behind yt-dlp copies the cookies of every request, and of every redirect, into a new jar with this policy."""
    policy = http.cookiejar.DefaultCookiePolicy
    real = policy.return_ok_domain

    def return_ok_domain(self, cookie, request):
        return real(self, cookie, request) and (
            cookie.domain.startswith('.') or cookie.domain == http.cookiejar.eff_request_host(request)[1])

    policy.return_ok_domain = return_ok_domain


class MatPageIE(InfoExtractor):
    IE_NAME = 'mat:page'
    IE_DESC = False  # not in the list of supported sites
    _VALID_URL = (r'matpick:(?P<run>[0-9a-f]{32}):(?:scan|(?P<gen>gen)|(?P<what>get|own):(?P<key>[\w-]{1,100}))'
                  r':(?P<id>(?i:https?)://.+)')

    def _stop(self, code, text=''):
        raise ExtractorError(f'MATPICK {code}: {text}', expected=True)

    def _stop_for(self, exc, code='page'):
        """The code for a failure of the page itself."""
        text = rd.clean(exc)
        if 'MATPICK blocked' in text:
            self._stop('blocked', text)
        own = _CODE_RE.search(text)
        if own and own.group(1) == 'dash':
            code = 'dash'
        elif isinstance(exc, TimeoutError):
            code = 'slow'
        elif code == 'page' and self._what != 'scan':  # after a scan the app wants to know what the page said
            code = {'busy': 'busy', 'net': 'net'}.get(_trouble(getattr(exc, 'cause', None) or exc), code)
        self._stop(code, text)

    def _real_extract(self, url):
        try:
            return self._run(url)
        except BaseException:
            _leave()
            raise

    def _run(self, url):
        m = self._match_valid_url(url)
        page, key, what = m.group('id'), m.group('key'), m.group('what') or m.group('gen') or 'scan'
        typed, page = page, page.partition(':')[0].lower() + page[page.index(':'):]  # "Https://", as phones write it
        if _ran or [m.group('run')] != self._configuration_arg('run', ie_key='matpage'):
            self._stop('run', 'not asked for by the app')
        _ran.append(1)
        _one_line_each(self._downloader)
        if key and not rd.KEY_RE.fullmatch(key):
            self._stop('key', 'not a key')
        want = None
        if what == 'gen':
            want = _WANT_RE.fullmatch(','.join(self._configuration_arg('want', ie_key='matpage')))
            if not want or int(want.group(2)) < 1:
                self._stop('key', 'what the first pass saw is missing')
        try:
            port = urlsplit(page).port
            self._host = ascii_host(urlsplit(page).hostname)
        except ValueError:
            port, self._host = 0, None
        if not self._host or port == 0:
            self._stop('page', 'not a link')

        self._started = time.monotonic()
        self._end = self._started + {'gen': GENERIC}.get(what, COLLECT)
        self._lock, self._matched, self._bytes, self._cut = threading.Lock(), {}, 0, False
        self._stats, self._longest, self._known = {'v': 1}, MAX_PLAYLIST, {}
        self._what, self._tries, self._unread = what, len(WAITS) if what == 'get' else 1, []
        ie = self._dedicated(page)
        if what == 'own' and (not ie or '__youtubedl_smuggle' in page):
            self._stop('gone', 'no extractor for this link')
        if what != 'own' and ie:
            self._stop('dedicated', ie.IE_NAME)

        egress = self._configuration_arg('net', ie_key='matpage') == ['egress']
        for name in ('CurlCFFI', 'Websockets'):  # these connect in ways that the guard cannot see
            self._downloader._request_director.handlers.pop(name, None)
        Guard.start(page, self._downloader.proxies, egress=egress, typed=what != 'own')
        if not Guard.proven() or not _dash_is_counted():
            self._stop('guard', 'the checks do not work with this version of yt-dlp')

        if what == 'own':
            return self._own(key, page, ie, typed)
        if what == 'gen':
            return self._generic(page, want)
        self._split_cookies()
        return self._get(key, page) if what == 'get' else self._scan(page)

    # -- which extractor of yt-dlp takes a link --------------------------------------------------

    def _dedicated(self, url):
        """Each link once, ``MAX_MATCHES`` links in a run, never after the deadline: one comparison asks 1800 extractors."""
        if url in self._matched:
            return self._matched[url]
        if len(self._matched) >= MAX_MATCHES or time.monotonic() > self._end:
            return None
        found = next((ie for ie in self._downloader._ies.values()
                      if ie.ie_key() not in ('Generic', self.ie_key()) and ie.suitable(url)), None)
        self._matched[url] = found
        return found

    # -- network ---------------------------------------------------------------------------------

    def _until(self):
        return getattr(Guard.local, 'end', self._end)

    def _open(self, url, parent=None, tries=None, patient=True, **headers):
        """The answer to one request. Each request is repeated for itself: behind a proxy that drops connections without a
        word every second one fails."""
        return self._again(lambda: self._ask(url, parent, headers), patient, tries)

    def _ask(self, url, parent, headers):
        from yt_dlp.networking import Request

        left = self._until() - time.monotonic()
        if left <= 0:
            raise TimeoutError('no time left')
        if self._bytes > MAX_TOTAL:
            self._cut = True
            raise net.Spent('too much data')
        if parent:
            headers = {**headers, 'Referer': _origin(parent)}
        jar = self._home if ascii_host(urlsplit(url).hostname) == self._host else self._jar
        Guard.local.hops = 1 + MAX_REDIRECTS
        try:
            return self._downloader.urlopen(Request(url, headers=headers, extensions={
                'timeout': max(0.5, min(REQUEST_TIMEOUT, left)), 'cookiejar': jar}))
        finally:
            Guard.local.hops = None

    def _again(self, job, patient=True, tries=None):
        """Does *job* again when it failed for a moment: twice at a download, once in a scan. Only at a download, and when
        *patient*, also for a name without an address and for a server that does not answer: with many frames of ads that
        takes too long. What was repeated in *job* itself is not repeated again."""
        patient = patient and self._tries > 1
        for wait in (*WAITS[:self._tries if tries is None else tries], None):
            try:
                return job()
            except Exception as exc:
                again = _timed_out(exc) or _trouble(exc) in ('busy', 'net')
                if (wait is None or not again or getattr(exc, 'mat_tried', False) or time.monotonic() + wait + 1 > self._until()
                        or not patient and (_timed_out(exc) or _NOBODY_RE.search(str(exc)))):
                    exc.mat_tried = True
                    raise
                time.sleep(wait)
                self._new_connections()

    def _new_connections(self):
        """yt-dlp keeps connections for the next request. One of them was dead, so the others may be, too."""
        for handler in list(self._downloader._request_director.handlers.values()):
            try:
                handler._clear_instances()
            except Exception:  # noqa: BLE001 - not every handler keeps some, and another version may do it in another way
                pass

    def _read(self, res, limit, start=b''):
        """Up to *limit* bytes, *start* included. Out of time is an error, not a short answer."""
        out = bytearray(start)
        while len(out) < limit:
            if time.monotonic() > self._until():
                raise TimeoutError('no time left')
            block = res.read(min(65536, limit - len(out)))
            if not block:
                break
            out += block
            with self._lock:
                self._bytes += len(block)
            if self._bytes > MAX_TOTAL:
                self._cut = True
                raise net.Spent('too much data')
        return bytes(out)

    def _parallel(self, jobs):
        """Results in order: the value, the exception, or ``None`` when the time was over. The threads are daemons, so one
        that hangs does not hold the rest."""
        waiting, results, end = list(enumerate(jobs)), {}, self._end

        def work():
            Guard.local.worker, Guard.local.end = True, end
            while True:
                with self._lock:
                    if not waiting:
                        return
                    i, job = waiting.pop(0)
                try:
                    results[i] = job()
                except Exception as exc:  # noqa: BLE001
                    results[i] = exc

        total = len(waiting)
        threads = [threading.Thread(target=work, daemon=True) for _ in range(min(THREADS, total))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(max(0, end - time.monotonic()))
        return [results.get(i) for i in range(total)]

    # -- pages -----------------------------------------------------------------------------------

    def _page(self, url, parent):
        """``(final address, text, kind)``; the text is ``None`` when it is not a page. Its first bytes tell, not what the
        server calls it."""
        # the scan says at once that the page itself refuses it: the app has another way then
        res = self._open(url, parent, tries=0 if parent is None and self._tries < 2 else None, patient=parent is None)
        try:
            final, head = res.url, self._read(res, 4096)
            kind = rd.head_kind(head)
            if kind != 'page':
                return final, None, kind
            raw = self._read(res, MAX_PAGE, head) if len(head) == 4096 else head
            return final, rd.decode_page(raw, res.headers.get('Content-Type') or ''), kind
        finally:
            res.close()

    def _main_page(self, page):
        def work():
            Guard.resolve()
            Guard.strict = True
            try:
                return self._again(lambda: self._page(page, None))
            finally:
                Guard.strict = False

        got = self._parallel([work])[0]
        if got is None or isinstance(got, TimeoutError):
            self._stop('slow', 'the page does not answer in time')
        if isinstance(got, Exception):
            self._stop_for(got)
        final, text, _kind = got
        if text is None:
            self._stop('notpage', 'the link is not a page')
        final = final.split('#')[0]
        parsed = self._parsed(text, final)
        self._stats['page_bytes'] = len(text)
        self._inside = set(parsed['inside'])
        return final, parsed

    def _parsed(self, text, url):
        """Never far behind the deadline, however many pages wait to be read."""
        now = time.monotonic()
        parsed = rd.parse_page(text, url, min(now + rd.MAX_PARSE, max(self._end, now) + 1))
        self._cut = self._cut or parsed['late']
        return parsed

    def _frames(self, page, top, spare=None):
        """The pages in the frames, two levels deep: ``([(address, parsed)], [(link, extractor, parent)])``.
        A second call with *spare*, ``[(parent, link)]``, opens these too."""
        final, first = top
        found, embeds = [], []
        if spare is None:
            self._seen, self._opened = {page.split('#')[0], final}, 0
            if final != page.split('#')[0] and (ie := self._dedicated(final)):
                embeds.append((final, ie, final))
        seen, opened = self._seen, self._opened
        level = [(final, u) for u in first['frames']] if spare is None else spare
        for _depth in range(MAX_DEPTH):
            todo = []
            for parent, link in level:
                link = link.split('#')[0]
                if link in seen or rd.media_ext(link):  # a file in a frame is already among the videos
                    continue
                if time.monotonic() > self._end or opened >= MAX_FRAMES and len(self._matched) >= MAX_MATCHES:
                    break
                seen.add(link)
                if ie := self._dedicated(link):
                    embeds.append((link, ie, parent))
                elif opened < MAX_FRAMES:
                    opened += 1
                    todo.append((parent, link))
            level = []
            for (parent, link), got in zip(todo, self._parallel([lambda p=p, u=u: self._again(lambda: self._page(u, p), False) for p, u in todo])):
                if got is None or isinstance(got, Exception) and _timed_out(got):
                    self._cut = True
                    self._unread.append(got)
                elif isinstance(got, Exception) and (why := _trouble(got)) and not _NOBODY_RE.search(str(got)):
                    self._cut = self._cut or why != 'denied'  # its videos may be missing in the list
                    self._unread.append(got)
                elif isinstance(got, tuple) and got[1]:
                    where = got[0].split('#')[0]
                    seen.add(where)
                    parsed = self._parsed(got[1], where)
                    self._inside |= parsed['inside']
                    found.append((where, parsed))
                    level += [(where, u) for u in parsed['frames']]
                elif isinstance(got, tuple) and got[2]:  # the frame shows a file
                    found.append((parent, {'title': '', 'image': None, 'spare': [], 'media': [
                        {'via': 'frame', 'urls': [link], 'image': None, 'title': ''}]}))
        self._cut = self._cut or time.monotonic() > self._end
        self._stats['frames'] = self._opened = opened
        return found, embeds[:MAX_CANDIDATES]

    def _candidates(self, pages, top):
        """The videos written in *pages*, each address once. A video with several sources gives one item for each of them;
        ``of`` is the first one."""
        videos, by_link = [], {}
        for where, parsed in pages:
            for m in parsed['media']:
                old = next((by_link[u] for u in m['urls'] if u in by_link), None)
                if old:
                    for name in ('image', 'title'):
                        old[name] = old.get(name) or m.get(name)
                    old['framed'] = old['framed'] and (parsed is not top or m.get('framed', m['via'] in ('text', 'script')))
                    old['said'] = old.get('said') or rd.number(m.get('duration'), 0.001, rd.MAX_DURATION)
                    if len(m['urls']) > len(old['written']):
                        old['written'], old['heights'] = m['urls'], m.get('heights') or {}
                        by_link.update({u: old for u in m['urls'] if u not in by_link})
                    continue
                if len(videos) >= MAX_CANDIDATES:
                    break
                video = {'written': m['urls'], 'heights': m.get('heights') or {}, 'page': where, 'framed': parsed is not top or m.get('framed', False),
                         'title': m['title'] or parsed['title'] or top['title'],
                         'image': m.get('image') or parsed['image'] or top['image'],
                         'said': rd.number(m.get('duration'), 0.001, rd.MAX_DURATION)}  # what the page says
                videos.append(video)
                by_link.update(dict.fromkeys(m['urls'], video))
        out, used = [], set()
        for video in videos:
            heights = video.pop('heights')
            urls = [u for u in video.pop('written') if u not in used and (rd.media_ext(u) or not self._dedicated(u))]
            sources = []
            for u in rd.few_sources(urls, heights):
                used.add(u)
                exact, loose = rd.identity(u)
                sources.append({**video, 'exact': exact, 'loose': loose, 'urls': [u], 'high': heights.get(u) or 0})
            for source in sources:
                source['of'] = sources[0]
            out += sources
        return out

    # -- several sources of one video ---------------------------------------------------------------

    @staticmethod
    def _together(sources):
        """The sources that could be read, in groups of one length: a trailer among them is another video."""
        groups = []
        for s in sources:
            for g in groups:
                length = next((x['duration'] for x in g if x.get('duration')), None)
                if not length or not s.get('duration') or abs(length - s['duration']) <= SAME_VIDEO:
                    g.append(s)
                    break
            else:
                groups.append([s])
        return groups

    @staticmethod
    def _summary(group):
        """What is shown of a video: the largest source that can be downloaded, and whether there is one."""
        free = [s for s in group if not s.get('drm') and not s.get('live')]
        best = max(free or group, key=lambda s: ((s.get('width') or 0) * (s.get('height') or 0), s['high']))
        return {'best': best, 'sources': free or group, 'drm': not free and any(s.get('drm') for s in group),
                'live': not free and any(s.get('live') for s in group),
                'length': next((s['duration'] for s in group if s.get('duration')), None)}

    def _alive(self, sources, results):
        """One item for each video that is worth to be shown; the key is made of its first living source."""
        shown, by_video = [], {}
        for s, r in zip(sources, results):
            by_video.setdefault(id(s['of']), []).append((s, r))
        for pairs in by_video.values():
            good = [s for s, r in pairs if isinstance(r, dict) and s['kind']]
            rest = [s for s, r in pairs if not isinstance(r, dict) and self._worth_showing(s, r)]
            for group in self._together(good) or [[s] for s in rest[:1]]:
                first = group[0]
                first['group'] = self._summary(group)
                first['variants'] = set().union(*(s.get('variants') or () for s in group))
                first['drm'], first['live'] = first['group']['drm'], first['group']['live']
                shown.append(first)
        return shown

    # -- facts of a video -------------------------------------------------------------------------

    def _playlist(self, url, parent):
        """``(final address, text, facts)`` of an HLS playlist."""
        res = self._open(url, parent)
        try:
            return self._read_playlist(res)
        finally:
            res.close()

    def _raw(self, res, head, limit):
        """A playlist of which *head* was read already: one byte more than *limit* when it is longer."""
        return head if 0 < len(head) < rd.HEAD else self._read(res, limit + 1, head)

    def _whole(self, res, head=b''):
        raw = self._raw(res, head, MAX_PLAYLIST)
        if len(raw) > MAX_PLAYLIST:
            raise rd.TooLong('the playlist is too long')
        return _text(raw)

    def _read_playlist(self, res, head=b''):
        """A scan reads the start of a long playlist, a download all of it."""
        raw = self._raw(res, head, self._longest)
        long, cut = len(raw) > MAX_PLAYLIST, len(raw) > self._longest
        if cut and self._longest > MAX_PLAYLIST:
            raise rd.TooLong('the playlist is too long')
        text = _text(raw[:raw.rfind(b'\n') + 1] if cut else raw)
        rd.check_playlist(text)
        return res.url, text, rd.read_hls(text, long, cut)

    def _facts(self, c, key=None):
        """Kind, length, frame size and fingerprint from the head of a file or its playlist, written into *c*. For a playlist
        the fingerprint is made in :meth:`_look`, from ``pieces``: what the playlist ``says``, the links of two segments of the ``picture`` and of
        each ``sound`` that is apart, or the ``lists`` of these sounds."""
        url, plain = c['urls'][0], rd.media_ext(c['urls'][0]) in ('m3u8', 'mpd')
        headers = {} if plain else {'Range': f'bytes=0-{rd.HEAD - 1}', 'Accept-Encoding': 'identity'}
        res = self._open(url, c['page'], **headers)
        try:
            size, ranged, final = _total_size(res), res.status == 206, res.url
            c['final'] = final
            head = self._read(res, rd.HEAD)
            kind = c['kind'] = rd.head_kind(head)
            whole = res if not ranged or size == len(head) else None
            if kind == 'hls':
                self._hls_facts(c, whole and self._read_playlist(whole, head), key)
                return c
            text = self._whole(whole, head) if kind == 'dash' and whole else None
        finally:
            res.close()
        facts, mark = {'sizes': []}, None
        if kind == 'dash':
            if text is None:
                res = self._open(url, c['page'])
                try:
                    final, text = res.url, self._whole(res)
                finally:
                    res.close()
            doc = rd.read_xml(text)
            try:
                count = rd.mpd_segments(doc, parse_duration)
            except Exception as exc:  # noqa: BLE001
                raise _DashTooLarge(rd.clean(exc, 80)) from None
            facts, c['dash'] = rd.read_dash(doc), (final, doc)
            if facts['duration'] and count <= MAX_DASH_PIECES and (pieces := self._dash_pieces(final, doc)):
                c['pieces'] = {'says': facts['print'], **pieces}
        elif kind == 'mp4':
            def read(offset, length):
                if offset + 16 <= len(head):
                    return head[offset:]
                part = self._open(url, c['page'], Range=f'bytes={offset}-{offset + length - 1}',
                                  **{'Accept-Encoding': 'identity'}) if ranged else None
                try:
                    return self._read(part, length) if part and part.status == 206 else b''
                finally:
                    if part:
                        part.close()
            facts = rd.read_mp4(read, size)
        elif kind == 'webm':
            facts = rd.read_webm(head)
        else:
            c['kind'] = None
            return c
        if kind in ('mp4', 'webm'):
            c['size'] = rd.number(size, 1, rd.MAX_FILE, True)
            mark = f"{size}|{facts.get('duration')}|{hashlib.sha256(head).hexdigest()}" if size else None
        self._keep(c, facts, mark)
        return c

    def _hls_facts(self, c, main, key):
        final, text, facts = main or self._playlist(c['urls'][0], c['page'])
        c['read'] = {}
        c['main'] = (final, text)
        sizes, drm, sounds = [], facts['drm'], []
        if facts['kind'] == 'master':
            c['master'], sizes = facts, facts['sizes']
            links = [urljoin(final, u) for _a, u in facts['streams']]
            c['variants'] = {rd.quality(u) for u in links}
            lowest = min(range(len(links)), key=lambda i: rd.bandwidth(facts['streams'][i][0]))
            sounds = self._sounds(final, facts, lowest)
            got = c['read'][links[lowest]] = self._playlist(links[lowest], c['page'])
            final, _text, facts = got
            if facts['kind'] == 'master':
                raise ValueError('a playlist of playlists of playlists')
        if facts['live']:
            facts = self._still(c, final, facts, key)
        facts = {**facts, 'sizes': sizes, 'drm': drm or facts['drm']}
        self._keep(c, facts, None)
        if facts['print'] and sounds is not None and (pieces := _joined(final, facts['pieces'])):
            c['pieces'] = {'says': facts['print'], 'picture': pieces, 'sound': [], 'lists': sounds}

    @staticmethod
    def _sounds(final, master, lowest):
        """The playlists of the sounds that are apart from the picture: two films may have the same picture in two languages.
        ``[]`` when there are too many: the picture alone is then the fingerprint, as before 1.2.0. ``None`` when one
        of them is damaged."""
        apart = [a for a in master['sounds'] if a.get('URI')]
        for some in (apart, [a for a in apart if a.get('GROUP-ID') == master['streams'][lowest][0].get('AUDIO')]):
            links = list(dict.fromkeys(a['URI'] for a in some))
            if len(links) <= MAX_SOUNDS:
                return _joined(final, links) or (None if apart else [])
        return []

    def _dash_pieces(self, final, doc):
        """The links of two segments of the smallest picture, and of each sound."""
        try:
            formats, _subs = self._parse_mpd_formats_and_subtitles(doc, mpd_base_url=urljoin(final, '.'), mpd_url=final)
            formats.sort(key=lambda f: (f.get('tbr') or 0, str(f.get('format_id'))))
            languages = {}  # one sound of each language: its other bitrates do not make it another film
            for f in formats:
                if f.get('vcodec') == 'none':
                    languages.setdefault(f.get('language') or id(f), f)
            sounds = list(languages.values())
            pictures = [f for f in formats if f.get('vcodec') != 'none'][:1]
            if len(sounds) > MAX_SOUNDS:
                sounds = []  # too many: the picture alone, as before 1.2.0
            if not pictures and not sounds:
                return None
            out = []
            for f in pictures + sounds:
                parts = list(f.get('fragments') or ())[:rd.LONG_PRINT]
                out.append(_joined(f.get('fragment_base_url') or f['url'], [part.get('url') or part.get('path') or '' for part in rd.two_of(parts) or [{}, {}]]))
            return {'picture': out[0], 'sound': [link for two in out[1:] for link in two], 'lists': []} if all(out) else None
        except Exception:  # noqa: BLE001 - it stays without a fingerprint
            return None

    def _look(self, videos, key=None):
        """Finishes the fingerprints of playlists: two films may be cut into the same lengths, so two pieces of the film go in,
        and two of each sound that is apart. Without them there is none. A scan looks at videos with similar links first and leaves requests for the rest;
        with a *key* only those of its length are looked at, and more than their first piece only when that one fits. A scan
        without room for the sounds of a video makes its fingerprint of the picture alone; a download takes that one too, and
        then marks the video ``partial``."""
        some = [c for c in videos if c.get('pieces') and not c.get('print') and (not key or rd.same_length(c, key))]
        if not key:
            some.sort(key=lambda c: not any(d is not c and rd.alike(c['loose'], d['loose']) for d in videos))
            some = _with_room(Guard.budget, some)

        wanted = rd.read_key(key)['print'] if key else None

        def look(link, c):
            res = self._open(link, c['page'], Range=f'bytes=0-{rd.PIECE - 1}', **{'Accept-Encoding': 'identity'})
            try:
                size, data = _total_size(res), self._read(res, rd.PIECE)
            finally:
                res.close()
            if not data:
                raise ValueError('an empty segment')
            return str(size), hashlib.sha256(data).hexdigest()

        def one(c):
            first, second = c['pieces']['picture']
            seen = look(first, c)
            half = rd.digest(c['pieces']['says'], *seen)[:6]
            if wanted and wanted[:6] != half:
                return half + '0' * 6  # another film
            rest = [*(look(second, c) if second != first else seen)]
            picture = half + rd.digest(*rest)[:6]  # what a scan without room for the sounds made
            if wanted == picture and (c['pieces']['sound'] or c['pieces']['lists']):
                c['partial'] = True  # its sounds are not known: another dub of it would be the same
                return picture
            links = [*c['pieces']['sound']]
            for link in c['pieces']['lists']:
                final, _text, facts = c['read'][link] = c['read'].get(link) or self._playlist(link, c['page'])
                if facts['kind'] != 'media' or not (facts['print'] or facts['live']) or not (pieces := _joined(final, facts['pieces'])):
                    raise ValueError('a sound that cannot be read')
                rest.append(facts['name'])
                links += pieces
            seen = {link: look(link, c) for link in dict.fromkeys(links)}
            return half + rd.digest(*rest, *(word for link in links for word in seen[link]))[:6]

        failed = []
        for c, got in zip(some, self._parallel([lambda c=c: one(c) for c in some])):
            c['print'], c['pieces'] = got if isinstance(got, str) else None, None
            if not c['print']:
                failed.append((c, got))
        return failed

    def _still(self, c, url, facts, key):
        """A playlist without its last line: a stream that goes on, or a film whose maker forgot the line. A stream has more
        after the length of a segment. What stays unclear can be chosen, only its length is not told."""
        film = {**facts, 'live': False, 'duration': facts['total'], 'print': facts['name']}
        unclear = {**facts, 'live': facts['sequence'] > 1}
        said = key and rd.read_key(key)['length']
        if said and abs(facts['total'] - said) <= 1.0:
            again = facts  # as long as at the scan
        elif facts['target'] > STILL_WAIT or time.monotonic() + facts['target'] + 3 > self._until():
            again = None
        else:
            time.sleep(facts['target'] + 1)
            try:
                again = self._playlist(url, c['page'])[2]
            except Exception:  # noqa: BLE001
                again = None
        if again and (again['name'], again['sequence']) != (facts['name'], facts['sequence']):
            return facts
        c['open'] = not unclear['live'] or bool(again)
        if again and again['last'] == facts['last'] and facts['sequence'] <= 1:
            return film
        return {**unclear, 'live': not c['open']}

    @staticmethod
    def _keep(c, facts, mark):
        """Every number passes its limits here, before a key is made of it."""
        c['duration'] = rd.number(facts.get('duration'), 0.001, rd.MAX_DURATION)
        c['live'], c['drm'] = bool(facts.get('live')), bool(facts.get('drm'))
        c['width'], c['height'] = _largest(facts.get('sizes'))
        c['print'] = rd.digest(mark) if mark else None

    # -- videos of dedicated extractors -------------------------------------------------------------

    def _embed(self, url, ie):
        name = ie.ie_key()
        video_id = str(self._downloader.get_info_extractor(name).get_temp_id(url) or url)
        exact = rd.digest('embed', name, video_id)
        return {'exact': exact, 'loose': exact, 'strict': True, 'kind': 'embed', 'urls': [url], 'ie': name,
                'ie_id': video_id, 'title': '', 'image': None}

    def _embed_facts(self, c):
        """Asks the extractor. It may answer with another link: followed for two steps, to see whether it is a list."""
        link, name = c['urls'][0], c['ie']
        for _step in range(1 + MAX_EMBED_STEPS):
            info = self._downloader.get_info_extractor(name).extract(link) or {}
            kind = info.get('_type') or 'video'
            c['title'] = c['title'] or rd.clean(info.get('title'))
            if kind in ('playlist', 'multi_video'):
                c['many'] = True
                return
            if kind == 'video':
                break
            link = info.get('url') or ''
            name = info.get('ie_key') or (ie := self._dedicated(link)) and ie.ie_key()
            if not name or name == self.ie_key() or not _LINK_RE.match(link):
                raise ValueError('leads nowhere')
        else:
            raise ValueError('leads too far')
        formats = [f for f in info.get('formats') or [] if isinstance(f, dict)]
        c['duration'] = rd.number(info.get('duration'), 0.001, rd.MAX_DURATION)
        c['width'], c['height'] = _largest([
            (f['width'], f['height']) for f in formats
            if rd.number(f.get('width'), 1, rd.MAX_SIDE) and rd.number(f.get('height'), 1, rd.MAX_SIDE)
            and f.get('vcodec') != 'none'])
        c['live'] = bool(info.get('is_live')) or info.get('live_status') in ('is_live', 'is_upcoming')
        c['drm'] = bool(formats) and all(f.get('has_drm') is True for f in formats)
        pictures = [info.get('thumbnail'), *(t.get('url') for t in reversed(info.get('thumbnails') or []))]
        c['image'] = next((u for u in pictures if isinstance(u, str)), None)

    # -- cookies --------------------------------------------------------------------------------

    def _split_cookies(self):
        """The cookies of the person go to the very host that was typed, not to its sub-domains. Whatever the hosts set
        themselves lives in a second jar, for this run."""
        from yt_dlp.cookies import YoutubeDLCookieJar

        _one_host_cookies()
        self._home, self._jar = YoutubeDLCookieJar(), YoutubeDLCookieJar()
        host = self._host if '.' in self._host or ':' in self._host else self._host + '.local'  # as http.cookiejar does
        for c in self._downloader.cookiejar:
            domain = c.domain.lstrip('.').lower()
            if domain == host or c.domain.startswith('.') and host.endswith('.' + domain) and not net.is_ip(host):
                self._home.set_cookie(http.cookiejar.Cookie(
                    c.version, c.name, c.value, None, False, host, False, False, c.path, c.path_specified,
                    c.secure, c.expires, c.discard, None, None, {}))
        self._downloader.params['cookiefile'] = None  # it would write its cookies into the file it got

    def _hand_over_cookies(self):
        """From here on yt-dlp opens the links: the same rule for it."""
        jar = self._downloader.cookiejar
        jar.clear()
        for cookie in (*self._jar, *self._home):
            jar.set_cookie(cookie)

    # -- scan -----------------------------------------------------------------------------------

    @staticmethod
    def _refused(exc):
        """Refused in here or by the gate of the server. Such a link is not offered, and nobody is told why."""
        answer = getattr(exc, 'response', None)
        return ('MATPICK blocked' in str(exc) or not _trouble(exc) and (
            answer is not None and bool(answer.headers.get('X-Egress-Refused'))
            or Guard.egress and 'Tunnel connection failed' in str(exc)))

    def _scan(self, page):
        budget = Guard.budget = Budget(MAX_SCAN_REQUESTS, MAX_SCAN_PER_HOST, self._host)
        final, top = self._main_page(page)
        frames, embeds = self._frames(page, (final, top))
        videos = self._candidates([(final, top), *frames], top)
        self._stats['collect_s'] = round(time.monotonic() - self._started, 2)
        self._end = self._started + DEADLINE

        players = {}
        for link, ie, parent in embeds:
            c = self._embed(link, ie)
            players.setdefault(c['exact'], c)['page'] = parent
        players = list(players.values())
        known = set(self._configuration_arg('known', ie_key='matpage', casesense=True))
        for c in players:
            c['known'] = f"{c['ie']}:{c['ie_id']}" in known
        ask = [c for c in players if not c['known']][:MAX_EMBEDS_READ]
        for c in ask:
            c['failed'] = True  # until its extractor has answered

        def ask_players():
            for c in ask:
                try:
                    self._embed_facts(c)
                    c['failed'] = False
                except Exception:  # noqa: BLE001 - it stays in the list without facts
                    pass

        results = self._read_all(videos, None, [ask_players] if ask else [])
        items = self._alive(videos, results)
        there = {u for c in items if not c.get('failed') for s in c['group']['sources'] for u in s['urls']}
        spare = [(where, inner) for where, parsed in [(final, top), *frames] for u, inner in parsed['spare'] if u not in there]
        if spare:
            more, embeds = self._frames(page, (final, top), spare)
            for link, ie, parent in embeds:
                c = self._embed(link, ie)
                c |= {'page': parent, 'known': f"{c['ie']}:{c['ie_id']}" in known, 'failed': True}
                if all(c['exact'] != p['exact'] for p in players):
                    players.append(c)
            more = [c for c in self._candidates(more, top) if c['urls'][0] not in there]
            found = self._read_all(more, None)
            opened, better = {u for where, parsed in [(final, top), *frames] for u, _inner in parsed['spare']}, self._alive(more, found)
            items = [c for c in items if not (better and c.get('failed') and c['urls'][0] in opened)] + better
            results += found
        self._cut = self._cut or None in results or time.monotonic() > self._end
        self._end = min(self._end, time.monotonic() + LOOK)
        self._look(items)
        self._end = self._started + DEADLINE
        shown = self._tidy(items)
        for c in players:
            c['title'] = c['title'] or top['title']
        shown = (shown + players)[:MAX_CANDIDATES]
        self._stats['complete'] = not self._cut and not budget.hit
        images = self._images(shown)
        self._stats |= {
            'requests': budget.used, 'bytes': self._bytes, 'matches': len(self._matched),
            'seconds': round(time.monotonic() - self._started, 2), 'blocked': len(Guard.blocked) + len(self._inside)}
        Guard.budget = None
        return {'_type': 'playlist', 'id': 'page', 'title': top['title'], 'webpage_url': page, 'mat_scan': self._stats,
                'mat_images': images, 'entries': [self._entry(page, c) for c in shown]}

    def _read_all(self, videos, key, more=()):
        """The facts of all *videos*: the first source of each one before the others, which use what is left."""
        order = sorted(range(len(videos)), key=lambda i: videos[i]['of'] is not videos[i])
        got = self._parallel([lambda c=videos[i]: self._again(lambda: self._facts(c, key)) for i in order] + [*more])
        results = dict(zip(order, got))
        return [results[i] for i in range(len(videos))]

    def _worth_showing(self, c, result):
        ext = rd.media_ext(c['urls'][0])
        if result is not None and self._refused(result) or getattr(result, 'status', None) in (404, 410):
            return False
        if not ext and (isinstance(result, dict) or _why_unread(result) in ('gone', 'denied')):
            return False
        for name in ('duration', 'width', 'height', 'size', 'print', 'pieces'):  # half read
            c[name] = None
        c['kind'], c['failed'] = {'m3u8': 'hls', 'mpd': 'dash', 'webm': 'webm'}.get(ext, 'mp4'), True
        return True

    @staticmethod
    def _tidy(videos):
        """One line for one video."""
        qualities = set().union(*(c.get('variants') or () for c in videos))
        kept = {}
        for c in videos:
            if 'master' not in c and rd.quality(c['urls'][0]) in qualities:
                continue  # one quality of a video whose main playlist is in the list
            same = (c['exact'], c.get('print') or len(kept))  # only what has the same content is one video
            kept.setdefault(same, c)
        kept = list(kept.values())
        for c in kept:
            others = [d for d in kept if d is not c]
            c['twin'] = any(d['exact'] == c['exact'] and not (c.get('print') and d.get('print')) for d in others)
            others = [d for d in others if rd.alike(d['loose'], c['loose'])]
            c['strict'] = bool(c.get('print')) and any(d.get('print') == c['print'] for d in others)
            # nothing is known of its content: the link is enough when it is the only one in its place
            c['crowd'] = bool(others) and (bool(c.get('print')) or not rd.only_signed(c['urls'][0]) or any(
                rd.place(d['urls'][0]) == rd.place(c['urls'][0]) for d in others))
        return kept

    def _images(self, videos):
        """At most eight different pictures. Their first bytes tell what they are."""
        wanted = {}
        for c in videos:
            if isinstance(c.get('image'), str) and len(wanted) < MAX_IMAGES:
                wanted.setdefault(c['image'], c['page'])

        def one(link):
            res = self._open(link, wanted[link], tries=0)
            try:
                data = self._read(res, MAX_IMAGE + 1)
            finally:
                res.close()
            good = data.startswith(_PICTURES) or data[:4] == b'RIFF' and data[8:12] == b'WEBP'
            return data if good and len(data) <= MAX_IMAGE else None

        pictures, index, total = [], {}, 0
        for link, data in zip(wanted, self._parallel([lambda u=u: one(u) for u in wanted])):
            if isinstance(data, bytes) and total + len(data) <= MAX_IMAGES_TOTAL:
                total += len(data)
                index[link] = len(pictures)
                pictures.append(base64.b64encode(data).decode('ascii'))
        for c in videos:
            c['image'] = index.get(c.get('image'))
        return pictures

    @staticmethod
    def _entry(page, c):
        group = c.get('group') or {'best': c, 'length': c.get('duration')}
        best = group['best']
        link = urlsplit(best['urls'][0])
        moved = next((s['final'] for s in (best, c) if s.get('final') not in (None, s['urls'][0])), best['urls'][0])
        return {'_type': 'url', 'url': page, 'ie_key': 'Generic', 'title': rd.clean(c['title']), 'mat_pick': {
            'key': rd.make_key(c), 'kind': best['kind'], 'title': rd.clean(c['title']),
            'host': (ascii_host(link.hostname) or '')[:253],
            'frame_host': (ascii_host(urlsplit(c['page']).hostname) or '')[:253],
            'file': rd.clean(unquote(link.path.rstrip('/').rpartition('/')[2]), 80),
            'duration': group['length'] or c.get('said'), 'width': best.get('width'), 'height': best.get('height'),
            'size': best.get('size'), 'image': c.get('image'), 'ie': c.get('ie'),
            'final_url': rd.plain_link(moved) or rd.plain_link(best['urls'][0]),
            **{name: bool(c.get(name)) for name in ('live', 'drm', 'twin', 'many', 'failed', 'known', 'framed')}}}

    # -- the download ---------------------------------------------------------------------------

    def _get(self, key, page):
        Guard.budget = Budget(MAX_GET_REQUESTS, MAX_GET_PER_HOST, self._host, reserve=KEPT_FOR_QUALITIES)
        final, top = self._main_page(page)
        videos = self._candidates([(final, top)], top)
        self._end, self._longest = self._started + GET_DEADLINE, MAX_LONG_PLAYLIST
        exact, print_ = (rd.read_key(key)[name] for name in ('exact', 'print'))
        chosen = why = None
        if print_ and any(c['exact'] == exact for c in videos):
            chosen, why = self._match(key, videos)
        if not chosen or chosen['print'] != print_:  # else: found on the page itself, the frames stay closed
            pages, spare = [(final, top)], None
            for _round in range(2):
                self._end = self._started + (COLLECT if spare is None else GET_DEADLINE / 2)
                frames, embeds = self._frames(page, (final, top), spare)
                self._end = self._started + GET_DEADLINE
                for link, ie, _parent in embeds:
                    if self._embed(link, ie)['exact'] == exact:
                        Guard.budget = None
                        return self.url_result(link, ie=ie.ie_key())
                pages += frames
                last = _round or not any(parsed['spare'] for _where, parsed in pages)
                chosen, why = self._match(key, self._candidates(pages, top), stop=last)
                if chosen or last:
                    break
                spare = [(where, inner) for where, parsed in pages for _u, inner in parsed['spare']]
        if not chosen:
            if self._unread:
                self._stop_unread(self._unread, 'a frame of the page cannot be read, the selected video may be in there')
            self._stop('gone', f'the selected video is not on the page any more ({why})')
        if chosen['drm']:
            self._stop('drm', 'this video is DRM protected')
        if chosen['live']:
            self._stop('live', 'a live stream')
        headers = {'Referer': _origin(chosen['page'])}
        try:
            formats = self._all_formats(chosen['sources'], headers)
        except ExtractorError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._stop_unread([exc], exc)
        Guard.budget = None
        self._hand_over_cookies()
        return {'id': exact, 'title': chosen['title'] or self._host, 'formats': formats,
                'duration': chosen['length'], 'http_headers': headers, 'webpage_url': page}

    def _match(self, key, videos, stop=True):
        """``(video, why)``. Reads only the videos whose address is close to the one of the key, then the other sources of
        that video. One of these takes its place when it does not answer any more."""
        k = rd.read_key(key)
        exact, print_ = k['exact'], k['print']
        near = [c for c in videos if c['exact'] == exact]
        more = [c for c in videos if c['exact'] != exact and rd.alike(c['loose'], k['loose'])]
        places = {rd.place(c['urls'][0]) for c in near}
        alone = len({id(c['of']) for c in near + [c for c in more if print_ or rd.place(c['urls'][0]) in places]}) < 2
        if len(near) > MAX_NEAR:
            return None, 'too many alike'

        def read(some, look=True):
            for c in some:
                c |= self._known.get(c['urls'][0]) or {}
            new = [c for c in some if 'kind' not in c]
            for c, result in zip(new, self._parallel([lambda c=c: self._again(lambda: self._facts(c, key)) for c in new])):
                c['kind'] = c.get('kind') if isinstance(result, dict) else None
                c['got'] = True if isinstance(result, dict) else result
            for c, result in self._look([c for c in some if look and c['kind']], key):
                if _why_unread(result) not in ('gone', 'denied'):
                    c['got'] = result  # it is there, but which one it is cannot be seen now
            for c in some:
                self._known[c['urls'][0]] = {k: v for k, v in c.items() if k not in ('of', 'title', 'image', 'page', 'high')}

        read(near)
        if print_ and not k['strict'] and not any(c['kind'] and c.get('print') == print_ for c in near):
            if len(more) > MAX_NEAR:
                more = [c for c in more if c['loose'][:6] == k['loose'][:6]] or more
            if len(more) <= MAX_NEAR:
                read(more)
                near += more
            elif not near:
                return None, 'too many alike'
        one = {}  # two sources of one video with the same name are no question
        for c in near:
            if c['kind'] and ((id(c['of']), c['exact']) not in one or c.get('print') == print_):
                one[id(c['of']), c['exact']] = c
        same = [c for c in one.values() if c['exact'] == exact and c.get('print') == print_]
        if len(same) > 1 and any(c.get('partial') for c in same):
            chosen, why = None, 'ambiguous'  # known by the picture alone: two dubs of one film look the same
        else:
            chosen, why = rd.choose(key, list(one.values()), alone)
        videos_of = {id(c['of']) for c in ([chosen] if chosen else near) if chosen or c['exact'] == exact}
        mates = [c for c in videos if id(c['of']) in videos_of]
        read(mates, look=False)
        groups = [g for i in videos_of for g in self._together([c for c in mates if c['kind'] and id(c['of']) == i])]
        if chosen:
            group = next(g for g in groups if any(c is chosen for c in g))
            return {**chosen, **self._summary(group), 'print': chosen.get('print') or '0'}, why
        for group in groups:
            seen = self._summary(group)
            gone = any(c['exact'] == exact and not c['kind'] and rd.same_video({**c, 'print': None}, key, alone)
                       for c in mates if c['of'] is group[0]['of'])
            if gone and k['length'] and seen['length'] and abs(seen['length'] - k['length']) <= SAME_VIDEO:
                return {**group[0], **seen, 'print': None}, 'another source'
        if not stop:
            return None, why
        for c in near:
            if isinstance(c['got'], _DashTooLarge) and c['exact'] == exact:
                self._stop('dash', rd.clean(c['got']))
        results = [c['got'] for c in near if c['got'] is not True]
        if any(_why_unread(r) != 'gone' for r in results):
            self._stop_unread(results, 'the video is there, but it cannot be read to the end')
        if near and why == 'gone':
            why = rd.clean(results[0], 100) if results else 'what its link leads to is not a video, or another one'
        return None, why

    def _stop_unread(self, results, text):
        """The video did not go away when it is only too long, or too slow, or when the server has no time for it."""
        codes = {_why_unread(r): r for r in results if not isinstance(r, (dict, tuple))}
        code = next((c for c in ('large', 'slow', 'busy', 'net', 'page', 'denied') if c in codes), 'gone')
        self._stop(code, rd.clean(codes[code] if code == 'page' else f'{text} ({codes[code]})' if codes.get(code) else text))

    def _all_formats(self, sources, headers):
        """The formats of all sources, without those of a source that fails now."""
        out, failed = [], None
        for n, c in enumerate(sorted(sources, key=lambda c: 'master' in c)):
            try:
                formats = self._formats(c, headers, MAX_STREAMS // len(sources))
            except Exception as exc:  # noqa: BLE001
                failed = failed or exc
                continue
            for f in formats:
                if not f.get('height') and c['high'] and f.get('vcodec') != 'none':
                    f['height'] = c['high']  # as the page calls it
                if n:
                    f['format_id'] = f"{f['format_id']}-s{n}"
            out = formats + out  # of two that are alike yt-dlp takes the last one
        if not out:
            raise failed
        self._sort_files(out)
        return out

    def _sort_files(self, formats):
        """MP4 and WebM of one video: yt-dlp takes the higher one, then the kind that is wanted. It would look at the sizes of
        the files first, and those say nothing about two different kinds. A height that only one of them has does not either."""
        files = [f for f in formats if f.get('protocol') is None and f.get('ext') in ('mp4', 'webm') and 'fragments' not in f]
        if len({f['ext'] for f in files}) > 1:
            unknown = not all(f.get('height') for f in files)
            for f in files:
                f['filesize'] = None
                if unknown:
                    f['width'] = f['height'] = None
        if str(self._downloader.params.get('merge_output_format') or '').startswith('webm'):
            self._downloader.params['prefer_free_formats'] = True  # this is the only video of the run

    def _formats(self, c, headers, most=MAX_STREAMS):
        """yt-dlp gets the text of every playlist, so it does not read one again without a limit."""
        if c['kind'] == 'dash':
            final, doc = c['dash']
            formats, _subs = self._parse_mpd_formats_and_subtitles(
                doc, mpd_id='dash', mpd_base_url=urljoin(final, '.'), mpd_url=final)
        elif c['kind'] != 'hls':
            formats = [{'url': c['urls'][0], 'format_id': 'http', 'ext': c['kind'], 'width': c['width'],
                        'height': c['height'], 'filesize': c['size']}]
        elif 'master' not in c:
            final, text = c['main']
            formats = [{'url': final, 'format_id': 'hls', 'ext': 'mp4', 'protocol': 'm3u8_native',
                        'hls_media_playlist_data': text}]
        else:
            formats = self._qualities(c, headers, most)
        if not formats:
            self._stop('gone', 'nothing that can be downloaded')
        return formats

    def _qualities(self, c, headers, most):
        """Best stream for the wish of the person first, then its sound, then the rest while requests are left."""
        final, master = c['main'][0], c['master']
        formats, _subs = self._parse_m3u8_formats_and_subtitles(
            rd.write_master(master), final, 'mp4', m3u8_id='hls', headers=headers)
        groups = {}
        for a in master['sounds']:
            groups.setdefault(a.get('GROUP-ID'), []).append(a)
        # a group in which one member has no link is inside the picture stream
        apart = {name: {urljoin(final, a['URI']) for a in members}
                 for name, members in groups.items() if all(a.get('URI') for a in members)}
        needs = {urljoin(final, u): apart[a['AUDIO']] for a, u in master['streams'] if a.get('AUDIO') in apart}
        formats = self._sorted(formats)
        sounds = [f for f in formats if f.get('vcodec') == 'none']
        pictures = [f for f in formats if f.get('vcodec') != 'none']
        for f in pictures:
            if f['url'] in needs:
                f['acodec'] = 'none'  # also when the playlist does not name the codecs
        Guard.budget.release()

        failed, sizes = [], [len(text) for _final, text, _facts in c['read'].values()]
        done, locked, tried = [], False, 0  # done: (link in the main playlist, format)

        def read(some):
            nonlocal tried, locked
            some = some[:max(0, most - tried)]
            tried += len(some)
            before = len(done)
            for f, got in zip(some, self._parallel([lambda f=f: self._stream(c, f['url']) for f in some])):
                if isinstance(got, tuple) and got[2]['kind'] == 'media' and (c.get('open') or not got[2]['live']):
                    if got[2]['drm']:
                        locked = True
                    else:
                        done.append((f['url'], {**f, 'url': got[0], 'hls_media_playlist_data': got[1]}))
                        sizes.append(len(got[1]))
                elif not isinstance(got, tuple):
                    failed.append(got)
            return len(done) > before

        def first_of(some):
            """Reads one after the other until one is good. ``(that one, those not tried)``"""
            some = list(some)
            while some and tried < most:
                f = some.pop(0)
                if read([f]):
                    return f, some
            return None, some

        if pictures:
            best, pictures = first_of(pictures)
            if best is None:
                if locked:
                    self._stop('drm', 'this video is DRM protected')
                self._stop_unread(failed, 'the picture cannot be read')
            if wanted := needs.get(best['url']):
                mine, others = [f for f in sounds if f['url'] in wanted], [f for f in sounds if f['url'] not in wanted]
                sound, mine = first_of(mine)
                if sound is None:
                    sound, others = first_of(others)
                if sound is None:
                    self._stop_unread(failed, 'the sound of this video cannot be read')
                sounds = mine + others
        both = min(len(pictures), len(sounds))
        room = max(0, MAX_QUALITIES - sum(sizes)) // max(1, *sizes)  # all of them stay in memory during the download
        read(([f for pair in zip(pictures, sounds) for f in pair] + pictures[both:] + sounds[both:])[:room])
        if not any(f.get('vcodec') == 'none' for _u, f in done):
            done = [(u, f) for u, f in done if u not in needs]  # never a film without its sound
        return [f for _u, f in done]

    def _stream(self, c, url):
        return c['read'].get(url) or self._again(lambda: self._playlist(url, c['page']))

    def _sorted(self, formats):
        """Best first, by the wish of the person (``-S``)."""
        try:
            info = {'formats': list(formats)}
            self._downloader.sort_formats(info)
            if len(info['formats']) == len(formats):
                return info['formats'][::-1]
        except Exception:  # noqa: BLE001 - not the same in every version of yt-dlp
            pass
        return sorted(formats, key=lambda f: (f.get('height') or 0, f.get('tbr') or 0), reverse=True)

    def _own(self, key, page, ie, typed):
        exact = rd.KEY_RE.fullmatch(key).group(1)
        if exact not in (self._embed(page, ie)['exact'], rd.digest('embed', ie.ie_key(), typed)):
            self._stop('gone', 'not the video of the key')
        # only the address of the proxy: a link from a page never opens this network
        got = self._parallel([lambda: Guard.resolve() or True])[0]
        if isinstance(got, Exception):
            self._stop_for(got)
        if got is None:
            self._stop('slow', 'no address')
        return self.url_result(page, ie=ie.ie_key())

    # -- the generic extractor ----------------------------------------------------------------------

    def _generic(self, page, want):
        """What the first pass did, inside the guard. One video or one list comes out, or nothing."""
        Guard.pin = True
        Guard.budget = Budget(MAX_GET_REQUESTS, MAX_GET_PER_HOST, self._host)
        generic = self._downloader.get_info_extractor('Generic')

        def work():
            Guard.resolve()
            info = generic.extract(page)
            for _step in range(MAX_GENERIC_STEPS):  # a page that has moved, or a page that names the link of its video
                kind = (info or {}).get('_type')
                if kind not in ('url', 'url_transparent') or info.get('ie_key') not in (None, 'Generic'):
                    break
                link = info.get('url') or ''
                if not _LINK_RE.match(link):
                    raise ValueError('leads to something that is not a page')
                if self._dedicated(link.split('#')[0]):
                    break
                known = {k: v for k, v in info.items() if v is not None and k not in _OF_THE_LINK}
                info = generic.extract(link)
                if kind == 'url_transparent' and info:  # what the page says about it goes first, as yt-dlp does it
                    info = {**info, **known}
                    if info.get('_type') == 'url':
                        info['_type'] = kind
            else:
                if info.get('_type') in ('url', 'url_transparent'):
                    raise ValueError('leads from page to page')
            if (info or {}).get('_type') == 'playlist':
                info['entries'] = list(info.get('entries') or [])
            return info

        info = self._parallel([work])[0]
        if Guard.blocked:
            self._stop('blocked', Guard.blocked[0])
        if info is None or isinstance(info, TimeoutError):
            self._stop('slow', 'the page does not answer in time')
        if isinstance(info, Exception):
            self._stop_for(info, 'drm' if 'DRM protected' in str(info) else 'page')
        if info.get('_type') not in (None, 'video', 'playlist'):
            self._stop('gone', 'the page leads somewhere else now')
        if info.get('is_live'):
            self._stop('live', 'a live stream')
        self._compare(info, want)
        for item in [info, *info.get('entries', ())]:
            item |= {k: rd.clean(item[k]) or '-' for k in _NAMES if isinstance(item.get(k), str)}
        Guard.budget = None
        return {'extractor': 'generic', 'extractor_key': 'Generic', 'webpage_url': page, **info}

    def _compare(self, info, want):
        """The same videos as in the first pass, as far as names and lengths can tell."""
        mark, count, length = want.groups()
        videos = info['entries'] if info.get('_type') == 'playlist' else [info]
        count = int(count)
        if len(videos) < count or count < 20 and len(videos) != count:
            self._stop('gone', 'not as many videos as before')
        names = [[self._id_of(v) for v in videos[:count]], [self._id_or_link(v) for v in videos[:count]]]
        if not any(all(n) and rd.digest('gen', *n) == mark for n in names):
            self._stop('gone', 'not the videos of before')
        now = rd.number(info.get('duration'), 0.001, rd.MAX_DURATION)
        if info.get('_type') != 'playlist' and length and now and abs(now - int(length) / 1000) > 1.0:
            self._stop('gone', 'not as long as before')

    @staticmethod
    def _id_or_link(video):
        """What the first pass shows of an entry when it does not open it (``--flat-playlist``)."""
        return str(video.get('id') or sanitize_url(video.get('url')) or '')

    def _id_of(self, video):
        """What the first pass goes by after it opened the entry: the id from a dedicated extractor, or the link of a plain
        file, which has no id of its own."""
        if video.get('_type') in ('url', 'url_transparent'):
            link = str(sanitize_url(video.get('url')) or '')
            ie = video.get('ie_key') or (found := self._dedicated(link)) and found.ie_key()
            if ie in (None, 'Generic'):
                return link
            if not video.get('id'):
                return str(self._downloader.get_info_extractor(ie).get_temp_id(link) or '')
        return str(video.get('id') or '')
