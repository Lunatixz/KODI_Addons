#   Copyright (C) 2026 Lunatixz
#
#
# This file is part of Kodi PowerToys
#
# Kodi PowerToys is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# Kodi PowerToys is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with Kodi PowerToys.  If not, see <http://www.gnu.org/licenses/>.
# -*- coding: utf-8 -*-
from globals import *
import base64, hmac, json, os, re, threading, urllib.error, urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse

WEB_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'web')
MAX_EXEC_BODY = 262144
MAX_EXEC_COMMANDS = 50
MAX_EXEC_TARGETS = 50
_METHOD_RE = re.compile(r'^[A-Za-z0-9_]+\.[A-Za-z0-9_]+$')
_CRED_RE = re.compile(r'(://[^/\s:@]+:)([^/\s@]+)(@)')
_POWERTOYS_ACTIONS = {
    'PowerToys.Wake': 'WakePeers',
    'PowerToys.RunScraper': 'RunScraper',
    'PowerToys.RunClean': 'RunClean',
    'PowerToys.RunRefresh': 'RunRefresh',
}

_INTRO_CACHE = None   # full JSONRPC.Introspect, fetched once per process
_EP_CACHE = {'ts': 0, 'items': None}   # all-episodes memo (episodeid-only methods)

def _introspect():
    global _INTRO_CACHE
    if _INTRO_CACHE is None:
        _INTRO_CACHE = sendJSON({"method": "JSONRPC.Introspect", "params": {}}).get('result') or {}
    return _INTRO_CACHE

def _type_str(el, intro):
    # unwrap one union/schema element to a plain type string (Kodi unions optional
    # params as [{type:integer},{type:null}] - raw arrays stringify to [object Object])
    if isinstance(el, str): return None if el == 'null' else el
    if isinstance(el, list):
        for e2 in el:
            r = _type_str(e2, intro)
            if r: return r
        return None
    if isinstance(el, dict):
        et = el.get('type')
        if isinstance(et, str): return None if et == 'null' else et
        if isinstance(et, list):
            for e2 in et:
                r = _type_str(e2, intro)
                if r: return r
        ref = el.get('$ref')
        if ref:
            td = intro.get('types', {}).get(ref) or {}
            if isinstance(td.get('type'), str): return td['type']
            if isinstance(td.get('type'), (list, dict)):
                r = _type_str(td.get('type'), intro)
                if r: return r
    return None

def _param_type(param, intro):
    t = param.get('type')
    if isinstance(t, str): return t
    if isinstance(t, (list, dict)):
        for el in (t if isinstance(t, list) else [t]):
            r = _type_str(el, intro)
            if r: return r
    ref = param.get('$ref')
    if ref:
        td = intro.get('types', {}).get(ref) or {}
        if isinstance(td.get('type'), str): return td['type']
        if isinstance(td.get('type'), (list, dict)):
            r = _type_str(td.get('type'), intro)
            if r: return r
        if 'enum' in td: return 'string'
        if td: return 'object'
    return 'string'

def _resolve_enum(param, intro):
    # enums live at any depth: inline, array items, union elements, a $ref'd type
    # def, or that def's own items (List.Attributes style) - walk the worklist
    work, seen = [param], set()
    while work:
        src = work.pop(0)
        if not isinstance(src, dict) or id(src) in seen: continue
        seen.add(id(src))
        if 'enum' in src: return src['enum']
        for key in ('items', 'type'):
            v = src.get(key)
            if isinstance(v, dict): work.append(v)
            elif isinstance(v, list): work.extend(x for x in v if isinstance(x, dict))
        ref = src.get('$ref')
        if ref and ref not in seen:
            seen.add(ref)
            td = intro.get('types', {}).get(ref)
            if isinstance(td, dict): work.append(td)
    return None

def _first_ref(el):
    # first $ref anywhere in a schema node (inline, unions, items)
    if isinstance(el, dict):
        if el.get('$ref'): return el['$ref']
        for k in ('type', 'items'):
            r = _first_ref(el.get(k))
            if r: return r
    elif isinstance(el, list):
        for x in el:
            r = _first_ref(x)
            if r: return r
    return None

def _schema_for(method):
    if method.startswith('PowerToys.'):
        return {'method': method, 'description': 'Kodi PowerToys action', 'params': []}
    intro = _introspect()
    m = intro.get('methods', {}).get(method)
    if not m: return None
    params = []
    for p in (m.get('params') or []):
        if not isinstance(p, dict) or not p.get('name'): continue
        d = {'name': p['name'], 'required': bool(p.get('required')), 'type': _param_type(p, intro)}
        if p.get('description'): d['description'] = p['description']
        enum = _resolve_enum(p, intro)
        prim = [v for v in enum if isinstance(v, (str, int, float, bool))] if enum else []
        if prim and d['type'] == 'object' and p.get('name') == 'properties':
            # schema quirk seen in the wild: 'properties' typed object although it is
            # semantically a string list - canonicalize so the UI shows checkboxes
            d['type'] = 'array'
            d['itemsEnum'] = prim
        elif prim and d['type'] == 'array':
            d['itemsEnum'] = prim
        elif prim:
            # primitives only - dropdown labels must never stringify to objects
            d['enum'] = prim
        if d['type'] == 'object':
            # structured object (sort/limits/...): expose the member fields so the
            # UI can render typed sub-controls instead of a raw {} box
            own = p.get('properties')
            src = own if isinstance(own, dict) else (intro.get('types', {}).get(_first_ref(p)) or {})
            props = src.get('properties')
            req_list = src.get('required') if isinstance(src.get('required'), list) else []
            if isinstance(props, dict):
                fields = []
                for fname, fspec in props.items():
                    if not isinstance(fspec, dict): continue
                    fd = {'name': fname, 'required': bool(fspec.get('required')) or fname in req_list,
                          'type': _param_type(fspec, intro)}
                    if fspec.get('description'): fd['description'] = fspec['description']
                    fe = _resolve_enum(fspec, intro)
                    if fe:
                        fp = [v for v in fe if isinstance(v, (str, int, float, bool))]
                        if fp: fd['enum'] = fp
                    fields.append(fd)
                if fields: d['fields'] = fields
        params.append(d)
    return {'method': method, 'description': m.get('description') or '', 'params': params}

def _options(kind, arg):
    # live value lists for dropdowns (IDs and names fetched from this Kodi instance)
    try:
        if kind == 'movies':
            items = sendJSON({"method": "VideoLibrary.GetMovies", "params": {"properties": ["title", "year"]}}).get('result', {}).get('movies', [])
            return [{'value': i.get('movieid'), 'label': '%s (%s)' % (i.get('title') or '?', i.get('year') or '?')} for i in items]
        if kind == 'tvshows':
            items = sendJSON({"method": "VideoLibrary.GetTVShows", "params": {"properties": ["title"]}}).get('result', {}).get('tvshows', [])
            return [{'value': i.get('tvshowid'), 'label': i.get('title') or i.get('label') or '?'} for i in items]
        if kind == 'episodes':
            if arg:
                items = sendJSON({"method": "VideoLibrary.GetEpisodes", "params": {"tvshowid": int(arg), "properties": ["title", "season", "episode"]}}).get('result', {}).get('episodes', [])
                return [{'value': e.get('episodeid'), 'label': 'S%02dE%02d %s' % (e.get('season') or 0, e.get('episode') or 0, e.get('title') or '')} for e in items]
            now = time.time()   # all-episodes list: N+1 query, memoized 5 min
            if _EP_CACHE['items'] is not None and now - _EP_CACHE['ts'] < 300: return _EP_CACHE['items']
            out = []
            for s in sendJSON({"method": "VideoLibrary.GetTVShows", "params": {"properties": ["title"]}}).get('result', {}).get('tvshows', []):
                eps = sendJSON({"method": "VideoLibrary.GetEpisodes", "params": {"tvshowid": s.get('tvshowid'), "properties": ["title", "season", "episode"]}}).get('result', {}).get('episodes', [])
                for e in eps:
                    out.append({'value': e.get('episodeid'), 'label': '%s S%02dE%02d %s' % (s.get('title') or '', e.get('season') or 0, e.get('episode') or 0, e.get('title') or '')})
            _EP_CACHE['ts'] = now
            _EP_CACHE['items'] = out
            return out
        if kind == 'seasons':
            if not arg: return []
            items = sendJSON({"method": "VideoLibrary.GetSeasons", "params": {"tvshowid": int(arg)}}).get('result', {}).get('seasons', [])
            return [{'value': s.get('seasonid'), 'label': s.get('label') or ('Season %s' % s.get('season'))} for s in items]
        if kind == 'artists':
            items = sendJSON({"method": "AudioLibrary.GetArtists", "params": {}}).get('result', {}).get('artists', [])
            return [{'value': i.get('artistid'), 'label': str(i.get('artist') or i.get('label') or i.get('artistid'))} for i in items]
        if kind == 'albums':
            items = sendJSON({"method": "AudioLibrary.GetAlbums", "params": {"properties": ["title", "artist"]}}).get('result', {}).get('albums', [])
            out = []
            for i in items:
                a = i.get('artist')
                if isinstance(a, list): a = ', '.join(str(x) for x in a)
                out.append({'value': i.get('albumid'), 'label': '%s%s' % (i.get('title') or '?', ' - ' + a if a else '')})
            return out
        if kind == 'profiles':
            items = sendJSON({"method": "Profiles.GetProfiles", "params": {}}).get('result', {}).get('profiles', [])
            return [{'value': p.get('profileid'), 'name': str(p.get('name') or p.get('label') or ''),
                     'label': str(p.get('name') or p.get('label') or p.get('profileid'))} for p in items]
        if kind == 'addons':
            items = sendJSON({"method": "Addons.GetAddons", "params": {}}).get('result', {}).get('addons', [])
            return [{'value': i.get('addonid'), 'label': str(i.get('name') or i.get('label') or i.get('addonid'))} for i in items]
        if kind == 'sources':
            items = sendJSON({"method": "Files.GetSources", "params": {"media": "video"}}).get('result', {}).get('sources', [])
            return [{'value': i.get('file'), 'label': '%s (%s)' % (i.get('label') or '?', i.get('file'))} for i in items]
        if kind == 'playlists':
            items = sendJSON({"method": "Playlist.GetPlaylists", "params": {}}).get('result', {}).get('playlists', [])
            return [{'value': i.get('playlistid'), 'label': '%s #%s' % (i.get('type') or 'list', i.get('playlistid'))} for i in items]
        if kind == 'players':
            items = sendJSON({"method": "Player.GetActivePlayers", "params": {}}).get('result') or []
            if items:
                return [{'value': i.get('playerid'), 'label': str(i.get('type') or 'player') + ' player'} for i in items]
            return [{'value': 0, 'label': 'No active player (0)'}, {'value': 1, 'label': 'No active player (1)'}]
    except Exception as e:
        log('options(%s) failed: %s' % (kind, e), xbmc.LOGWARNING)
    return None

def _remote_error(e):
    # classify outbound failures so /exec says WHY a peer failed
    if isinstance(e, urllib.error.HTTPError):
        if e.code in (401, 403):
            return 'auth failed (peer rejected credentials - check Kodi webserver username/password)'
        return 'HTTP %s' % e.code
    if isinstance(e, TimeoutError):
        return 'timed out'
    if isinstance(e, urllib.error.URLError):
        reason = getattr(e, 'reason', e)
        if isinstance(reason, TimeoutError):
            return 'timed out'
        return 'unreachable (%s)' % reason
    return str(e)

_HDR_HINT_PATTERNS = (
    # Kodi 21 reports HDR10+ as hdr10 and misses the HDR10 base layer of DV
    # streams - release names usually carry the truth
    ('dolbyvision', r'(?:dovi|dv|dolby[ ._-]?vision)(?![a-z0-9])'),
    ('hdr10plus',   r'hdr10(?:(?:plus|p)(?![a-z0-9])|\+)'),
    ('hdr10',       r'hdr(?:10)?(?![a-z0-9+])'),
    ('hlg',         r'hlg(?![a-z0-9])'),
)
_HDR_HINTS = [(h, re.compile(r'(?<![a-z0-9])' + p, re.IGNORECASE)) for h, p in _HDR_HINT_PATTERNS]

def _hdr_hints(filename):
    # HDR formats named in the file name; extension ignored (.dv camera files give no hint)
    name = os.path.splitext(filename or '')[0]
    return [h for h, pat in _HDR_HINTS if pat.search(name)]

class PowerToysHandler(BaseHTTPRequestHandler):
    server_version = 'PowerToys/%s' % ADDON_VERSION

    def log_message(self, fmt, *args):
        log('webserver: %s - %s' % (self.address_string(), fmt % args))

    @property
    def svc(self):
        return self.server.service

    def _check_auth(self):
        if not REAL_SETTINGS.getSettingBool('WebServer_Auth'): return True
        header = self.headers.get('Authorization', '')
        if not header.startswith('Basic '): return False
        try:
            expected = '%s:%s' % (REAL_SETTINGS.getSetting('WebServer_User'), REAL_SETTINGS.getSetting('WebServer_Pass'))
            provided = base64.b64decode(header[6:]).decode('utf-8')
            return hmac.compare_digest(provided, expected)
        except Exception:
            return False

    def _check_origin(self):
        origin = self.headers.get('Origin')
        if not origin: return True
        host = (self.headers.get('Host') or '').lower()
        return urlparse(origin).netloc.lower() == host

    def _send_security_headers(self):
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')

    def _send_auth_challenge(self):
        self.send_response(401)
        self.send_header('WWW-Authenticate', 'Basic realm="Kodi PowerToys"')
        self.send_header('Content-Type', 'text/plain')
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(b'401 Unauthorized')

    def _send_json(self, data, status=200):
        body = json.dumps(data).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html, status=200):
        body = html.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, filepath, content_type):
        try:
            with open(filepath, 'rb') as f: body = f.read()
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(body)
        except FileNotFoundError:
            self.send_response(404)
            self._send_security_headers()
            self.end_headers()

    def _serve_index(self):
        self._send_file(os.path.join(WEB_ROOT, 'index.html'), 'text/html; charset=utf-8')

    def _local_ip(self):
        return self.svc.sync._local_ip if self.svc and self.svc.sync else '127.0.0.1'

    def _ping(self, ip, port):
        # quick reachability probe - zeroconf entries can outlive a dead box
        try:
            cmd = {"jsonrpc": "2.0", "method": "JSONRPC.Ping", "id": ADDON_ID}
            with urllib.request.urlopen(authRequest('http://%s:%d/jsonrpc' % (ip, port), cmd), timeout=1.5) as resp:
                return loadJSON(resp.read()).get('result') == 'pong'
        except Exception:
            return False

    def _get_instances(self):
        instances = [{'label': 'This device (%s)' % self._local_ip(), 'ip': self._local_ip(), 'port': 'local', 'self': True, 'reachable': True}]
        if self.svc and self.svc.sync:
            with self.svc.sync._lock:
                for name, peer in self.svc.sync.peers.items():
                    instances.append({'label': '%s (%s:%d)' % (peer.get('host', name), peer['ip'], peer['port']),
                                      'ip': peer['ip'], 'port': peer['port'], 'self': False,
                                      'reachable': self._ping(peer['ip'], peer['port'])})
        return instances

    def _encode_commands(self, commands):
        raw = json.dumps(commands, separators=(',', ':')).encode('utf-8')
        return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')

    def _decode_commands(self, encoded):
        try:
            padding = 4 - len(encoded) % 4
            if padding != 4: encoded += '=' * padding
            return json.loads(base64.urlsafe_b64decode(encoded))
        except Exception:
            return None

    def _execute_local(self, commands):
        responses = []
        for cmd in commands:
            method = cmd.get('method', '')
            if method == 'PowerToys.Wake':
                woken = self.svc.sync.wake_peers() if (self.svc and getattr(self.svc, 'sync', None)) else 0
                responses.append({'jsonrpc': '2.0', 'id': ADDON_ID, 'result': 'OK' if woken else 'No MACs configured'})
                continue
            if method in _POWERTOYS_ACTIONS:
                cmd = {"jsonrpc": "2.0", "method": "JSONRPC.NotifyAll",
                       "params": {"sender": ADDON_ID, "message": _POWERTOYS_ACTIONS[method], "data": {}},
                       "id": ADDON_ID}
                responses.append(loadJSON(xbmc.executeJSONRPC(dumpJSON(cmd))))
                continue
            cmd = dict(cmd)
            cmd['jsonrpc'] = '2.0'
            cmd['id'] = ADDON_ID
            resp = loadJSON(xbmc.executeJSONRPC(dumpJSON(cmd)))
            responses.append(resp)
            if method == 'VideoLibrary.Scan' and self.svc and getattr(self.svc, 'sync', None):
                path = (cmd.get('params') or {}).get('directory') or None
                self.svc.sync.queue_msg('ScanLibrary', {'path': path})
        return responses

    def _is_allowed_peer(self, ip, port):
        try:
            port = int(port)
        except (TypeError, ValueError):
            return False
        if not (1 <= port <= 65535):
            return False
        sync = getattr(self.svc, 'sync', None) if self.svc else None
        if not sync:
            return False
        target = (str(ip), port)
        with sync._lock:
            for p in list(sync.peers.values()) + list(sync._known_peers.values()):
                if (str(p.get('ip')), int(p.get('port', 0))) == target:
                    return True
        return False

    def _execute_remote(self, ip, port, commands):
        if not self._is_allowed_peer(ip, port):
            raise RuntimeError('target not in discovered or configured peers')
        port = int(port)
        responses = []
        for cmd in commands:
            method = cmd.get('method', '')
            if method in _POWERTOYS_ACTIONS:
                cmd = {"jsonrpc": "2.0", "method": "JSONRPC.NotifyAll",
                       "params": {"sender": ADDON_ID, "message": _POWERTOYS_ACTIONS[method], "data": {}},
                       "id": ADDON_ID}
            else:
                cmd = dict(cmd)
                cmd['jsonrpc'] = '2.0'
                cmd['id'] = ADDON_ID
            url = 'http://%s:%d/jsonrpc' % (ip, port)
            try:
                with urllib.request.urlopen(authRequest(url, cmd), timeout=10) as resp:
                    responses.append(loadJSON(resp.read()))
            except Exception as e:
                raise RuntimeError(_remote_error(e))
        return responses

    def _now_page(self):
        css = ('body{font-family:monospace;background:#1a1a2e;color:#e0e0e0;padding:16px}'
               '.card{background:#16213e;border-radius:12px;padding:18px;max-width:560px;margin:0 auto}'
               'h1{font-size:1.15em;color:#e94560;word-break:break-word}'
               'h2{font-size:.9em;color:#888;margin:14px 0 4px}'
               '.big{font-size:1.05em}.muted{color:#777;font-size:.85em;word-break:break-all}'
               '.bar{height:10px;background:#0a0a1a;border-radius:5px;overflow:hidden;margin-top:6px}'
               '.fill{height:100%;background:#e94560}.hdr{color:#ffd166}')
        head = ('<!DOCTYPE html><html><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                '<meta http-equiv="refresh" content="5">'
                '<title>Now Playing</title><style>%s</style></head><body>' % css)

        def esc(s):
            return str(s or '').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')

        def secs(t):
            t = t or {}
            return (t.get('hours', 0) or 0) * 3600 + (t.get('minutes', 0) or 0) * 60 + (t.get('seconds', 0) or 0)

        def fmt(s):
            return '%d:%02d:%02d' % (s // 3600, (s % 3600) // 60, s % 60)

        try:
            players = sendJSON({"method": "Player.GetActivePlayers"}).get('result') or []
            if not players:
                return head + '<div class="card"><h1>Nothing playing</h1></div></body></html>'
            props = sendJSON({"method": "Player.GetProperties", "params": {
                "playerid": players[0].get('playerid', 1),
                "properties": ["currentvideostream", "videostreams", "currentaudiostream",
                               "audiostreams", "speed", "time", "totaltime"]}}).get('result', {})
            labels = sendJSON({"method": "XBMC.GetInfoLabels", "params": {"labels": [
                "Player.Title", "Player.Filename", "VideoPlayer.HdrType",
                "VideoPlayer.VideoResolution", "VideoPlayer.VideoAspect",
                "System.ScreenResolution"]}}).get('result', {}) or {}
        except Exception as e:
            return head + '<div class="card"><h1>Error</h1><p class="muted">%s</p></div></body></html>' % esc(str(e))

        rows = []
        title = labels.get('Player.Title') or labels.get('Player.Filename') or ''
        if title: rows.append('<h1>%s</h1>' % esc(title))
        fn = labels.get('Player.Filename') or ''
        if fn and fn != title: rows.append('<div class="muted">%s</div>' % esc(fn))
        cur = props.get('currentvideostream') or {}
        # cover art embedded in a container shows up as a video stream - keep it only
        # when it is the current stream
        vids = [s for s in (props.get('videostreams') or [])
                if s.get('codec') not in ('mjpeg', 'png') or s.get('index') == cur.get('index')]
        vparts = [x for x in [cur.get('codec'),
                              '%sx%s' % (cur.get('width'), cur.get('height')) if cur.get('width') else '',
                              labels.get('VideoPlayer.VideoResolution'),
                              'aspect %s' % labels.get('VideoPlayer.VideoAspect') if labels.get('VideoPlayer.VideoAspect') else ''] if x]
        if len(vids) > 1: vparts.append('%d video streams' % len(vids))
        if vparts: rows.append('<h2>Video</h2><div class="big">%s</div>' % esc(' | '.join(vparts)))
        hdr = (labels.get('VideoPlayer.HdrType') or '').strip()
        hints = _hdr_hints(labels.get('Player.Filename'))
        if hdr or hints:
            parts = list(dict.fromkeys(hints))
            if hdr and hdr.lower() not in [h.lower() for h in hints]:
                parts.append('Kodi reports: %s' % hdr)
            rows.append('<h2>HDR</h2><div class="big hdr">%s</div>' % esc(' + '.join(parts)))
        audio = props.get('currentaudiostream') or {}
        aparts = [x for x in [audio.get('codec'),
                              '%sch' % audio.get('channels') if audio.get('channels') else ''] if x]
        if aparts: rows.append('<h2>Audio</h2><div class="big">%s</div>' % esc(' | '.join(aparts)))
        if labels.get('System.ScreenResolution'):
            rows.append('<h2>Screen</h2><div class="muted">%s</div>' % esc(labels.get('System.ScreenResolution')))
        elapsed, total = secs(props.get('time')), secs(props.get('totaltime'))
        if total:
            paused = '' if props.get('speed', 1) else ' (paused)'
            rows.append('<h2>Progress%s</h2><div class="muted">%s / %s</div>'
                        '<div class="bar"><div class="fill" style="width:%d%%"></div></div>'
                        % (paused, fmt(elapsed), fmt(total), min(100, int(elapsed * 100 / total))))
        return head + '<div class="card">%s</div></body></html>' % ''.join(r for r in rows if r)

    def _sync_status(self):
        svc = self.svc
        sync = getattr(svc, 'sync', None) if svc else None
        if not sync:
            return {'enabled': False, 'peers': [], 'outbox': [], 'schedules': {}}
        with sync._lock:
            peers = [{'name': n, 'ip': p.get('ip'), 'port': p.get('port'),
                      'host': p.get('host', n), 'manual': bool(p.get('manual'))}
                     for n, p in sync.peers.items()]
            outbox = [{'id': e.get('id'), 'msg': e.get('msg'), 'payload': e.get('payload'),
                       'pending_targets': [n for n, t in (e.get('targets') or {}).items() if not t.get('delivered')]}
                      for e in sync._entries]
        schedules = {}
        for fn in ('runScraper', 'runRefresh', 'runBackup', 'runTexture', 'runMusic', 'runRamFree'):
            ts = (svc._nextRun.get(fn) if hasattr(svc, '_nextRun') else 0) or svc.cache.get(fn) or 0
            schedules[fn] = time.strftime('%Y-%m-%d %H:%M', time.localtime(ts)) if ts else 'n/a'
        return {
            'enabled': REAL_SETTINGS.getSettingBool('Sync_Enabled'),
            'instance': svc.pid,
            'local_ip': sync._local_ip,
            'local_port': sync._local_web_port,
            'refresh_pending': bool(sync._refresh_pending),
            'peers': peers,
            'outbox': outbox,
            'schedules': schedules,
        }

    def _sync_page(self):
        st = self._sync_status()
        def esc(s):
            return str(s or '').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
        peers_html = ''.join('<li>%s (%s:%s)%s</li>' % (esc(p['host']), esc(p['ip']), esc(p['port']), ' [manual]' if p['manual'] else '') for p in st['peers']) or '<li class="muted">No peers discovered</li>'
        outbox_html = ''.join('<li>#%s %s -> %s</li>' % (esc(o['id']), esc(o['msg']), esc(', '.join(o['pending_targets']))) for o in st['outbox']) or '<li class="muted">Outbox empty</li>'
        sched_html = ''.join('<li>%s: %s</li>' % (esc(k), esc(v)) for k, v in st['schedules'].items())
        return ('<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                '<meta http-equiv="refresh" content="10"><title>PowerToys Sync Status</title>'
                '<style>body{font-family:monospace;background:#1a1a2e;color:#e0e0e0;padding:16px}'
                '.card{background:#16213e;border-radius:12px;padding:18px;max-width:640px;margin:0 auto}'
                'h1{font-size:1.15em;color:#e94560}h2{font-size:.95em;color:#888;margin:14px 0 4px}'
                'ul{margin:4px 0 10px 18px;padding:0}.muted{color:#777}</style></head><body>'
                '<div class="card"><h1>Sync &amp; Schedule Status</h1>'
                '<div class="muted">Instance: %s | Local: %s:%s | Sync: %s</div>'
                '<h2>Peers (%d)</h2><ul>%s</ul>'
                '<h2>Pending Outbox (%d)</h2><ul>%s</ul>'
                '<h2>Next Scheduled Runs</h2><ul>%s</ul></div></body></html>'
                % (esc(st.get('instance')), esc(st.get('local_ip')), esc(st.get('local_port')),
                   'ON' if st.get('enabled') else 'OFF', len(st['peers']), peers_html,
                   len(st['outbox']), outbox_html, sched_html))

    def do_GET(self):
        if not self._check_auth(): return self._send_auth_challenge()
        path = self.path.split('?')[0]
        query = self.path.split('?')[1] if '?' in self.path else ''

        if path == '/' or path == '/index.html':
            return self._serve_index()
        if path == '/style.css':
            return self._send_file(os.path.join(WEB_ROOT, 'style.css'), 'text/css')
        if path == '/app.js':
            return self._send_file(os.path.join(WEB_ROOT, 'app.js'), 'application/javascript')
        if path == '/qrcode.min.js':
            return self._send_file(os.path.join(WEB_ROOT, 'qrcode.min.js'), 'application/javascript')
        if path.startswith('/run/'):
            return self._serve_index()

        if path == '/api/v1/instances':
            return self._send_json({'instances': self._get_instances()})

        if path == '/api/v1/schema':
            from urllib.parse import parse_qs
            method = parse_qs(query).get('method', [''])[0]
            if not method: return self._send_json({'error': 'missing method parameter'}, 400)
            try:
                schema = _schema_for(method)
            except Exception as e:
                return self._send_json({'error': 'introspect failed: %s' % e}, 500)
            if not schema: return self._send_json({'error': 'method not found: %s' % method}, 404)
            return self._send_json(schema)

        if path == '/api/v1/options':
            from urllib.parse import parse_qs
            params = parse_qs(query)
            kind = params.get('kind', [''])[0]
            if not kind: return self._send_json({'error': 'missing kind parameter'}, 400)
            opts = _options(kind, params.get('tvshowid', [''])[0])
            if opts is None: return self._send_json({'error': 'unknown kind: %s' % kind}, 400)
            return self._send_json({'options': opts})

        if path == '/report':
            try:
                report = self.svc._cachedReport() if self.svc else 'Service not ready'
            except Exception as e:
                report = 'Report failed: %s' % e
            html = ('<!DOCTYPE html><html><head><meta charset="utf-8">'
                    '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
                    '<title>Kodi PowerToys - Health Report</title><style>'
                    'body{font-family:monospace;background:#1a1a2e;color:#a0d0a0;padding:16px}'
                    'pre{white-space:pre-wrap;word-break:break-all}</style></head><body><pre>%s</pre></body></html>'
                    % report.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))
            return self._send_html(html)

        if path == '/now':
            return self._send_html(self._now_page())

        if path == '/api/v1/sync':
            return self._send_json(self._sync_status())

        if path == '/sync':
            return self._send_html(self._sync_page())

        if path == '/log':
            from urllib.parse import parse_qs
            params = parse_qs(query)
            fname = 'kodi.old.log' if params.get('file', [''])[0] == 'old' else 'kodi.log'
            try:
                logdir = xbmcvfs.translatePath('special://logpath/')
                fpath = os.path.join(logdir, fname)
                size = os.path.getsize(fpath)
                with open(fpath, 'rb') as f:
                    if size > 2 * 1024 * 1024:  # ponytail: tail-only, cap read at 2MB
                        f.seek(size - 2 * 1024 * 1024)
                    raw = f.read()
                text = raw.decode('utf-8', 'replace')
                text = _CRED_RE.sub(r'\1***\3', text)
                try:
                    nlines = max(0, min(10000, int(params.get('lines', ['0'])[0] or 0)))
                except ValueError:
                    nlines = 0
                if nlines > 0:
                    text = '\n'.join(text.splitlines()[-nlines:])
                body = text.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'text/plain; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self._send_security_headers()
                self.end_headers()
                self.wfile.write(body)
            except FileNotFoundError:
                self.send_response(404)
                self.end_headers()
            except Exception as e:
                self._send_json({'error': str(e)}, 500)
            return

        if path == '/api/v1/qr':
            from urllib.parse import parse_qs
            params = parse_qs(query)
            commands_raw = params.get('commands', [''])[0]
            commands = loadJSON(commands_raw)
            if not commands: return self._send_json({'error': 'invalid or missing commands parameter'}, 400)
            if isinstance(commands, dict): commands = [commands]
            if not isinstance(commands, list) or len(commands) > MAX_EXEC_COMMANDS:
                return self._send_json({'error': 'invalid commands list'}, 400)
            for cmd in commands:
                if not isinstance(cmd, dict) or not isinstance(cmd.get('method'), str) or not _METHOD_RE.match(cmd['method']):
                    return self._send_json({'error': 'invalid JSON-RPC method'}, 400)
            encoded = self._encode_commands(commands)
            url = 'http://%s:%d/run/%s' % (self._local_ip(), self.server.server_address[1], encoded)
            return self._send_json({'url': url, 'encoded': encoded, 'commands': commands})

        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        if not self._check_auth(): return self._send_auth_challenge()
        if not self._check_origin(): return self._send_json({'error': 'cross-origin request rejected'}, 403)
        path = self.path.split('?')[0]

        if path == '/wake':
            woken = self.svc.sync.wake_peers() if (self.svc and getattr(self.svc, 'sync', None)) else 0
            return self._send_json({'woken': woken})

        if path == '/exec':
            try:
                length = int(self.headers.get('Content-Length', 0))
            except ValueError:
                return self._send_json({'error': 'invalid Content-Length'}, 400)
            if length <= 0:
                return self._send_json({'error': 'empty request body'}, 400)
            if length > MAX_EXEC_BODY:
                return self._send_json({'error': 'request body too large'}, 413)
            try:
                body = json.loads(self.rfile.read(length))
            except Exception:
                return self._send_json({'error': 'invalid JSON body'}, 400)
            if not isinstance(body, dict):
                return self._send_json({'error': 'JSON body must be an object'}, 400)

            commands = body.get('commands', [])
            targets = body.get('instances', ['local'])
            if not isinstance(commands, list) or not commands:
                return self._send_json({'error': 'no commands provided'}, 400)
            if not isinstance(targets, list) or not targets:
                return self._send_json({'error': 'invalid instances list'}, 400)
            if len(commands) > MAX_EXEC_COMMANDS or len(targets) > MAX_EXEC_TARGETS:
                return self._send_json({'error': 'too many commands or targets'}, 400)
            for cmd in commands:
                if not isinstance(cmd, dict) or not isinstance(cmd.get('method'), str) or not _METHOD_RE.match(cmd['method']):
                    return self._send_json({'error': 'invalid JSON-RPC method'}, 400)

            results = []
            for target in targets:
                try:
                    if target == 'local' or (isinstance(target, dict) and target.get('self')):
                        responses = self._execute_local(commands)
                        results.append({'instance': 'local', 'status': 'ok', 'responses': responses})
                    elif isinstance(target, dict):
                        responses = self._execute_remote(target['ip'], target['port'], commands)
                        results.append({'instance': '%s:%s' % (target['ip'], target['port']), 'status': 'ok', 'responses': responses})
                    elif isinstance(target, str) and ':' in target:
                        ip, port = target.rsplit(':', 1)
                        responses = self._execute_remote(ip, port, commands)
                        results.append({'instance': target, 'status': 'ok', 'responses': responses})
                    else:
                        results.append({'instance': str(target), 'status': 'error', 'error': 'unknown target format'})
                except Exception as e:
                    label = target if isinstance(target, str) else '%s:%s' % (target.get('ip'), target.get('port'))
                    results.append({'instance': label, 'status': 'error', 'error': str(e)})
            return self._send_json({'results': results})

        self.send_response(404)
        self.end_headers()


class PowerToysHTTPServer(ThreadingHTTPServer):
    # ThreadingHTTPServer: each request runs on its own daemon thread, so a slow
    # handler (/report walking a big library, a long /exec) can never block
    # shutdown() and hang Kodi's exit sequence
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr, service):
        self.service = service
        super().__init__(addr, PowerToysHandler)


_server = None
_thread = None
_server_port = None

def start_server(service):
    global _server, _thread, _server_port
    if _server: return
    port = REAL_SETTINGS.getSettingInt('WebServer_Port') or 9095
    try:
        _server = PowerToysHTTPServer(('0.0.0.0', port), service)
        _server_port = port
        _thread = threading.Thread(target=_server.serve_forever, daemon=True)
        _thread.start()
        log('webserver started on port %d' % port)
    except Exception as e:
        log('webserver failed to start: %s' % e, xbmc.LOGERROR)
        _server = None
        _server_port = None

def stop_server():
    global _server, _thread, _server_port
    if _server:
        try:
            _server.shutdown()   # stops the accept loop only; handler threads are daemons
            _server.server_close()
        except Exception as e:
            log('webserver stop error: %s' % e, xbmc.LOGWARNING)
        _server = None
        _thread = None
        _server_port = None
        log('webserver stopped')

def sync_server(service):
    enabled = REAL_SETTINGS.getSettingBool('WebServer_Enabled')
    port = REAL_SETTINGS.getSettingInt('WebServer_Port') or 9095
    if enabled and (_server is None or _server_port != port):
        if _server is not None:
            stop_server()
        start_server(service)
    elif not enabled and _server is not None:
        stop_server()
