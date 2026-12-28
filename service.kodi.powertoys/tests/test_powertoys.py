import json
import os
import sys
import time
import types
import unittest

LIB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'resources', 'lib')
if LIB_DIR not in sys.path:
    sys.path.insert(0, LIB_DIR)

_STATE = {
    'settings': {'Sync_Enabled': True, 'Run_Playing': False, 'Run_Idling': True, 'Start_Delay': 15},
    'conds': {},
    'builtins': [],
    'idle': 999,
    'rpc_handler': None,
}


def _install_kodi_mocks():
    class Monitor:
        def __init__(self): pass
        def abortRequested(self): return False
        def waitForAbort(self, t=0): return False

    class Player:
        def __init__(self): pass
        def isPlaying(self): return _STATE['conds'].get('Player.Playing', False)
        def getPlayingItem(self): raise RuntimeError('no item')

    class Addon:
        def __init__(self, id=''): pass
        def getAddonInfo(self, k): return '1.4.1' if k == 'version' else 'service.kodi.powertoys'
        def getLocalizedString(self, i): return str(i)
        def getSettingBool(self, k): return bool(_STATE['settings'].get(k, False))
        def getSettingInt(self, k): return int(_STATE['settings'].get(k, 0))
        def getSetting(self, k): return str(_STATE['settings'].get(k, ''))
        def setSetting(self, k, v): _STATE['settings'][k] = v

    xbmc = types.SimpleNamespace(
        LOGDEBUG=0, LOGINFO=1, LOGWARNING=2, LOGERROR=3,
        log=lambda *a: None,
        sleep=lambda ms: None,
        getCondVisibility=lambda k: _STATE['conds'].get(k, False),
        getSupportedMedia=lambda m: '.mkv|.mp4|.avi|.strm' if m == 'video' else '',
        executebuiltin=lambda c: _STATE['builtins'].append(c),
        getInfoLabel=lambda k: '',
        getGlobalIdleTime=lambda: _STATE['idle'],
        executeJSONRPC=lambda s: _STATE['rpc_handler'](s) if _STATE['rpc_handler'] else '{}',
        Monitor=Monitor,
        Player=Player,
    )
    xbmcaddon = types.SimpleNamespace(Addon=Addon)
    xbmcgui = types.SimpleNamespace(
        ListItem=lambda: {'mock_listitem': True},
        NOTIFICATION_ERROR=3, NOTIFICATION_WARNING=2,
        DialogProgressBG=lambda: types.SimpleNamespace(create=lambda *a, **kw: None, update=lambda *a, **kw: None, close=lambda: None),
    )
    xbmcvfs = types.SimpleNamespace(exists=lambda p: True)
    sys.modules['kodi_six'] = types.SimpleNamespace(xbmc=xbmc, xbmcaddon=xbmcaddon, xbmcgui=xbmcgui, xbmcvfs=xbmcvfs)
    sys.modules['simplecache'] = types.SimpleNamespace(
        SimpleCache=type('SimpleCache', (), {'get': lambda *a, **kw: None, 'set': lambda *a, **kw: None})
    )


_install_kodi_mocks()
import globals as g  # noqa: E402
import service       # noqa: E402
import texture       # noqa: E402


class PowerToysTests(unittest.TestCase):
    def setUp(self):
        _STATE['settings'] = {'Sync_Enabled': True, 'Run_Playing': False, 'Run_Idling': True, 'Start_Delay': 15}
        _STATE['conds'] = {}
        _STATE['builtins'] = []
        _STATE['idle'] = 999
        _STATE['rpc_handler'] = None
        self.svc = service.Service()

    def tearDown(self):
        self.svc.queue._wake.set()
        self.svc.sync.stop()

    def test_refresh_deferral_and_cooldown(self):
        _STATE['conds']['Player.Playing'] = True
        self.svc.requestLocalRefresh()
        self.assertEqual(_STATE['builtins'], [])
        self.assertTrue(self.svc._pendingLocalRefresh)

        _STATE['conds']['Player.Playing'] = False
        self.svc.requestLocalRefresh()
        self.assertEqual(_STATE['builtins'], ['Container.Refresh'])
        self.assertFalse(self.svc._pendingLocalRefresh)

        self.svc.requestLocalRefresh()
        self.assertEqual(len(_STATE['builtins']), 1)

    def test_broadcast_loop_dedup_and_pending(self):
        sent = []
        self.svc.sync._send_refresh = lambda n, ip, port: sent.append((n, ip, port))
        self.svc.sync.peers = {
            'p1': {'ip': '192.168.1.10', 'port': 8080},
            'p1_dup': {'ip': '192.168.1.10', 'port': 8080},
            'p2': {'ip': '192.168.1.11', 'port': 8080},
        }
        self.svc.sync._pending = {'tok': {'peer': 'p2', 'ip': '192.168.1.11', 'port': 8080, 'ts': time.time(), 'retries': 0}}
        self.svc.sync._broadcast_loop()
        self.assertEqual(sent, [('p1', '192.168.1.10', 8080)])

    def test_scrape_tv_existing_show_and_movies_loose_file(self):
        def rpc(s):
            req = json.loads(s)
            if req.get('method') == 'VideoLibrary.GetEpisodes':
                tid = req.get('params', {}).get('tvshowid')
                return json.dumps({'result': {'episodes': [{'file': f'smb://nas/tv/{"ShowA" if tid == 1 else "ShowB"}/S01E01.mkv'}]}})
            return '{}'
        _STATE['rpc_handler'] = rpc
        dirs = {
            'smb://nas/tv/': [
                {'file': 'smb://nas/tv/ShowA/', 'filetype': 'directory', 'label': 'ShowA'},
                {'file': 'smb://nas/tv/ShowB/', 'filetype': 'directory', 'label': 'ShowB'},
                {'file': 'smb://nas/tv/poster.jpg', 'filetype': 'file', 'label': 'poster.jpg'},
            ],
            'smb://nas/tv/ShowA/': [
                {'file': 'smb://nas/tv/ShowA/S01E01.mkv', 'filetype': 'file'},
                {'file': 'smb://nas/tv/ShowA/S01E02.mkv', 'filetype': 'file'},
            ],
            'smb://nas/tv/ShowB/': [
                {'file': 'smb://nas/tv/ShowB/S01E01.mkv', 'filetype': 'file'},
                {'file': 'smb://nas/tv/ShowB/tvshow.nfo', 'filetype': 'file'},
            ],
            'smb://nas/movies/': [
                {'file': 'smb://nas/movies/Loose.mkv', 'filetype': 'file', 'label': 'Loose.mkv'},
            ],
        }
        self.svc.getDirectory = lambda p: dirs.get(p, [])
        self.svc.scrapeTV('smb://nas/tv/', shows=[
            {'tvshowid': 1, 'file': 'smb://nas/tv/ShowA/'},
            {'tvshowid': 2, 'file': 'smb://nas/tv/ShowB/'},
        ])
        self.assertEqual(self.svc._tasks['scrapeDirectory'], {'smb://nas/tv/ShowA/'})

        self.svc._tasks['scrapeDirectory'].clear()
        self.svc.scrapeMovies('smb://nas/movies/', movies=[])
        self.assertEqual(self.svc._tasks['scrapeDirectory'], {'smb://nas/movies/'})

    def test_external_scan_and_downstream_forward(self):
        _STATE['rpc_handler'] = lambda s: json.dumps({'result': {'episode': {'file': 'smb://nas/tv/ShowA/S01E01.mkv'}}})
        pushed = []
        self.svc.sync.queue_msg = lambda msg, payload: pushed.append((msg, payload))
        self.svc.sync._known_peers = {'peerB': {'ip': '192.168.1.20', 'port': 8080}, 'peerC': {'ip': '192.168.1.21', 'port': 8080}}

        self.svc.monitor.onNotification('xbmc', 'VideoLibrary.OnScanStarted', '{}')
        self.svc.monitor.onNotification('xbmc', 'VideoLibrary.OnUpdate', json.dumps({'item': {'type': 'episode', 'id': 10}}))
        self.svc.monitor.onNotification('xbmc', 'VideoLibrary.OnScanFinished', '{}')
        self.assertTrue(any(m == 'ScanLibrary' and p.get('path') == 'smb://nas/tv/ShowA/' for m, p in pushed))

        pushed.clear()
        self.svc.getDirectory = lambda p: []
        self.svc.monitor._handle_peer_scan({'path': 'smb://nas/tv/ShowA/', 'token': 't1', 'ip': '192.168.1.20', 'instance': 'peerA'})
        self.assertTrue(any(m == 'ScanLibrary' and 'peerA' in (p.get('seen') or []) and self.svc.pid in (p.get('seen') or []) for m, p in pushed))

    def test_manual_peers_and_multisource_and_texture_art(self):
        _STATE['settings']['Sync_Manual_Peers'] = f"{self.svc.sync._local_ip}:8080, 10.0.0.5:8081, 10.0.0.6"
        self.svc.sync.load_manual_peers()
        self.assertIn('manual:10.0.0.5:8081', self.svc.sync.peers)
        self.assertIn('manual:10.0.0.6:8080', self.svc.sync.peers)
        self.assertFalse(any(p['ip'] == self.svc.sync._local_ip for p in self.svc.sync.peers.values()))

        _STATE['settings']['Scraper_TV_Folder'] = 'smb://nas/tv1/ | smb://nas/tv2/'
        self.assertEqual(self.svc._sourcePaths('Scraper_TV_Folder'), ['smb://nas/tv1/', 'smb://nas/tv2/'])

        _STATE['settings']['Scraper_TV_Folder'] = 'multipath://smb%3a%2f%2fnas%2ftv1%2f/smb%3a%2f%2fnas%2ftv2%2f/'
        self.assertEqual(self.svc._sourcePaths('Scraper_TV_Folder'), ['smb://nas/tv1/', 'smb://nas/tv2/'])

        # Outbox holds > 50 entries without dropping
        self.svc.sync._known_peers = {'peerB': {'ip': '192.168.1.20', 'port': 8080}}
        self.svc.sync._sweep = lambda: None
        self.svc.sync.save_outbox = lambda: None
        for i in range(60):
            self.svc.sync.queue_msg('ScanLibrary', {'path': f'smb://nas/tv/Show{i}/'})
        self.assertEqual(len(self.svc.sync._entries), 60)

        def rpc_art(s):
            m = json.loads(s).get('method')
            if m == 'VideoLibrary.GetSeasons':
                return json.dumps({'result': {'seasons': [{'art': {'poster': 'smb://nas/season.jpg'}}]}})
            if m == 'VideoLibrary.GetEpisodes':
                return json.dumps({'result': {'episodes': [{'art': {'thumb': 'smb://nas/ep.jpg'}}]}})
            return '{}'
        _STATE['rpc_handler'] = rpc_art
        urls = texture._libraryArtURLs()
        self.assertIn('smb://nas/season.jpg', urls)
        self.assertIn('smb://nas/ep.jpg', urls)
        self.assertEqual(texture._unwrapImageURL('image://smb%3a%2f%2fnas%2fep.jpg/'), 'smb://nas/ep.jpg')

    def test_remove_guards_and_outbox_ttl(self):
        # _removeMovie / _removeEpisode return False when RPC fails
        _STATE['rpc_handler'] = lambda s: json.dumps({'result': 'ERROR'})
        self.assertFalse(self.svc._removeMovie(1, 'smb://nas/m.mkv', 'test'))
        self.assertFalse(self.svc._removeEpisode(2, 'smb://nas/e.mkv', 'test'))

        # Expired outbox entries are dropped by _sweep
        self.svc.sync._entries = [{'id': 1, 'msg': 'ScanLibrary', 'payload': {'path': 'x'}, 'ts': 0, 'targets': {'p': {'ip': '1.2.3.4', 'port': 8080, 'fails': 0, 'next': 0, 'sent_ts': None, 'token': 't', 'delivered': False}}}]
        self.svc.sync.save_outbox = lambda: None
        self.svc.sync._sweep()
        self.assertEqual(self.svc.sync._entries, [])

    def test_scan_cooldown_and_chkupdate_backoff(self):
        scans = []
        _STATE['rpc_handler'] = lambda s: (scans.append(s), json.dumps({'result': 'OK'}))[1]
        self.svc.scrapeDirectory('smb://nas/tv/ShowA/')
        self.svc.scrapeDirectory('smb://nas/tv/ShowA/')  # blocked by 30min cooldown
        self.assertEqual(len(scans), 1)
        self.svc.scrapeDirectory('smb://nas/tv/ShowA/', force=True)
        self.assertEqual(len(scans), 2)

        # Failed scheduled run backs off 15min instead of retrying every 5s
        with self.svc._chkUpdate(lambda: False, 1):
            pass
        self.assertGreater(self.svc._nextRun.get('<lambda>', 0), time.time() + 800)

        # SystemExit inside _chkUpdate propagates cleanly without UnboundLocalError
        def _raise_exit():
            raise SystemExit(0)
        with self.assertRaises(SystemExit):
            with self.svc._chkUpdate(_raise_exit, 1):
                pass

    def test_soc_helpers(self):
        _STATE['settings']['Enable_Debugging'] = True
        self.svc.monitor.onSettingsChanged()
        self.assertTrue(g._DEBUG_ENABLED)
        self.assertEqual(self.svc.player.getPlayerItem(), {'mock_listitem': True})
        self.assertTrue(self.svc._verifySource('smb://nas/tv/Show/ep.mkv'))
        self.assertIn('smb://nas/tv/', self.svc._sourceCache)
        _STATE['idle'] = 5
        self.assertFalse(self.svc._chkIdle())
        _STATE['idle'] = 30
        self.assertTrue(self.svc._chkIdle())
        self.assertTrue(self.svc._yieldForUI(manual=False))

    def test_security_hardening_and_anti_flood(self):
        import base64
        import io
        import webserver

        # Peer IP validation rejects public/loopback/invalid IPs and accepts LAN/known peers
        self.assertFalse(self.svc.sync.is_known_peer_ip('8.8.8.8'))
        self.assertFalse(self.svc.sync.is_known_peer_ip('127.0.0.1'))
        self.assertFalse(self.svc.sync.is_known_peer_ip('not-an-ip'))
        self.assertTrue(self.svc.sync.is_known_peer_ip('192.168.1.50'))

        # Build a minimal handler without binding a socket
        def make_handler(headers, body=b''):
            h = object.__new__(webserver.PowerToysHandler)
            h.headers = headers
            h.rfile = io.BytesIO(body)
            h.wfile = io.BytesIO()
            h.path = '/exec'
            h.server = types.SimpleNamespace(service=self.svc)
            h._status = None
            h._resp_headers = []
            h.send_response = lambda code: setattr(h, '_status', code)
            h.send_header = lambda k, v: h._resp_headers.append((k, v))
            h.end_headers = lambda: None
            return h

        # SSRF guard: unlisted remote peer is rejected
        h_ssrf = make_handler({'Host': '192.168.1.10:9095'})
        with self.assertRaises(RuntimeError):
            h_ssrf._execute_remote('8.8.8.8', 8080, [{'method': 'JSONRPC.Ping'}])

        # CSRF Origin guard rejects cross-origin POSTs
        h_csrf = make_handler({'Host': '192.168.1.10:9095', 'Origin': 'http://evil.example'})
        self.assertFalse(h_csrf._check_origin())
        h_csrf.do_POST()
        self.assertEqual(h_csrf._status, 403)

        # Timing-safe Basic Auth
        _STATE['settings'].update({'WebServer_Auth': True, 'WebServer_User': 'admin', 'WebServer_Pass': 'secret'})
        good = base64.b64encode(b'admin:secret').decode('ascii')
        bad = base64.b64encode(b'admin:wrong').decode('ascii')
        self.assertTrue(make_handler({'Authorization': 'Basic ' + good})._check_auth())
        self.assertFalse(make_handler({'Authorization': 'Basic ' + bad})._check_auth())
        _STATE['settings']['WebServer_Auth'] = False

        # Oversized /exec body is rejected with 413
        h_big = make_handler({'Host': '192.168.1.10:9095', 'Content-Length': str(webserver.MAX_EXEC_BODY + 1)})
        h_big.do_POST()
        self.assertEqual(h_big._status, 413)

        # Invalid method name in /exec is rejected with 400
        payload = json.dumps({'commands': [{'method': 'bad method!'}], 'instances': ['local']}).encode('utf-8')
        h_bad = make_handler({'Host': '192.168.1.10:9095', 'Content-Length': str(len(payload))}, payload)
        h_bad.do_POST()
        self.assertEqual(h_bad._status, 400)

        # PowerToys.* custom schema resolves cleanly instead of 404
        self.assertEqual(webserver._schema_for('PowerToys.Wake')['params'], [])

        # Credential redaction regex scrubs embedded passwords
        redacted = webserver._CRED_RE.sub(r'\1***\3', 'smb://user:supersecret@192.168.1.2/share/movie.mkv')
        self.assertNotIn('supersecret', redacted)
        self.assertIn('smb://user:***@192.168.1.2/share/movie.mkv', redacted)

        # Drip-feed: _run() queues at most 5 tasks per tick from _tasks['scrapeDirectory']
        queued = []
        self.svc._que = lambda func, prio, *args, **kwargs: queued.append((func.__name__, args))
        self.svc.queue.snapshot = lambda: list(queued)
        self.svc._tasks['scrapeDirectory'] = {f'smb://nas/tv/Show{i}/' for i in range(12)}
        self.svc._run()
        self.assertEqual(len(queued), 5)
        self.assertEqual(len(self.svc._tasks['scrapeDirectory']), 7)

        # Only one scheduled job runs per _run() cycle
        queued.clear()
        self.svc._tasks['scrapeDirectory'].clear()
        ran = []
        self.svc.runScraper = lambda *a, **kw: (ran.append('scraper'), True)[1]
        self.svc.runRefresh = lambda *a, **kw: (ran.append('refresh'), True)[1]
        self.svc._nextRun = {'runScraper': 0, 'runRefresh': 0}
        self.svc._lastScheduledJob = 0
        _STATE['settings'].update({'Scraper_Enabled': True, 'Refresh_Enabled': True, 'Scraper_Interval_HOURS': 1, 'Refresh_Interval_DAYS': 7})
        self.svc._run()
        self.assertEqual(ran, ['scraper'])

    def test_peer_backoff_and_textureid(self):
        # Per-peer backoff holds all entries for an offline peer and clears on addService
        t = {'ip': '192.168.1.99', 'port': 8080, 'fails': 0, 'next': 0, 'sent_ts': None, 'token': 'sync:1:bed', 'delivered': False}
        self.svc.sync._deliver(1, 'ScanLibrary', {'path': 'smb://nas/tv/'}, 'bed', t)
        self.assertGreater(self.svc.sync._peer_backoff[('192.168.1.99', 8080)]['next'], time.time() + 40)

        # texture.recache_missing supports Kodi's 'textureid' field
        removed = []
        _STATE['rpc_handler'] = lambda s: (
            json.dumps({'result': {'textures': [{'textureid': 77, 'cachedurl': '/a/missing.jpg', 'url': 'image://x/'}]}})
            if 'GetTextures' in s else (removed.append(json.loads(s)['params']['textureid']), json.dumps({'result': 'OK'}))[1]
        )
        orig_exists = sys.modules['kodi_six'].xbmcvfs.exists
        sys.modules['kodi_six'].xbmcvfs.exists = lambda p: False
        try:
            self.assertEqual(texture.recache_missing(dry_run=False), 1)
            self.assertEqual(removed, [77])
        finally:
            sys.modules['kodi_six'].xbmcvfs.exists = orig_exists


if __name__ == '__main__':
    unittest.main()
