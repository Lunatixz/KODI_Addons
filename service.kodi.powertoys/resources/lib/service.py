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
from cqueue  import CustomQueue
from zeroconf import Zeroconf, ServiceBrowser
from texture import prune, recache_missing, maintenance as texture_maintenance, cache_stats, format_size
from webserver import start_server as startWebServer, stop_server as stopWebServer, sync_server as syncWebServer
import socket, urllib.request, threading, gc, ctypes, ipaddress

class Player(xbmc.Player):
    def __init__(self, monitor=None):
        super(Player, self).__init__()
        self.monitor = monitor
        self.service = monitor.service if monitor else None
        self.playingItem = {'listitem':xbmcgui.ListItem()}
        self._playingDB = {}
        
    def log(self, msg, level=xbmc.LOGDEBUG):
        return log('%s: %s'%(self.__class__.__name__,msg),level)

    def onPlayBackStarted(self):
        self.log('onPlayBackStarted')
        if self.service and not REAL_SETTINGS.getSettingBool('Run_Playing'):
            self.service._playing = True

    def onAVStarted(self):
        self.playingItem = {'listitem':self.getPlayerItem(), 'elapsed':self.getPlayedTime(), 'totaltime':self.getPlayerTime()}
        try:
            # capture library identity while VideoPlayer.* labels are valid (watched-state sync)
            self._playingDB = {'dbtype': xbmc.getInfoLabel('VideoPlayer.DBType') or '',
                               'dbid': int(xbmc.getInfoLabel('VideoPlayer.DBID') or '0'),
                               'file': self.getPlayerItem().getPath() or xbmc.getInfoLabel('VideoPlayer.Filename') or ''}
        except Exception:
            self._playingDB = {}
        self.log('onAVStarted, playingItem = %s'%(self.playingItem))

    def onPlayBackError(self):
        self.log('onPlayBackError')
        self._pushWatchedState()
        self.playingItem = self.onStop(self.playingItem)
        if self.service:
            self.service._playing = False
        
    def onPlayBackEnded(self):
        self.log('onPlayBackEnded')
        self._pushWatchedState()
        self.playingItem = self.onStop(self.playingItem)
        if self.service:
            self.service._playing = False
        
    def onPlayBackStopped(self):
        self.log('onPlayBackStopped')
        self._pushWatchedState()
        self.playingItem = self.onStop(self.playingItem)
        if self.service:
            self.service._playing = False

    def _pushWatchedState(self):
        # after playback, push fresh playcount/lastplayed/resume to peers via the sync outbox
        db, self._playingDB = self._playingDB, {}
        if not self.service or not db or db.get('dbtype') not in ('movie', 'episode') or not db.get('dbid'):
            return
        try:
            method, key = (('VideoLibrary.GetMovieDetails', 'movieid') if db['dbtype'] == 'movie'
                           else ('VideoLibrary.GetEpisodeDetails', 'episodeid'))
            d = sendJSON({"method": method, "params": {key: db['dbid'],
                          "properties": ["playcount", "lastplayed", "resume", "file"]}}).get('result', {})
            d = d.get('movie') or d.get('episode') or {}
            f = d.get('file') or db.get('file')
            if f and self.service.sync:
                self.service.sync.queue_msg('WatchedUpdate', {'items': {f: {
                    'playcount': d.get('playcount', 0),
                    'lastplayed': d.get('lastplayed'),
                    'resume': d.get('resume')}}})
        except Exception as e:
            self.log('_pushWatchedState: %s' % e, xbmc.LOGWARNING)

    def onStop(self, playingItem={}):
        self.log('onStop, playingItem = %s'%(self.playingItem))
        return {'listitem':xbmcgui.ListItem()}

    def getPlayerItem(self):
        try: return self.getPlayingItem()
        except Exception: return xbmcgui.ListItem()

    def getPlayerTime(self):
        try:    return (self.getTimeLabel('Duration') or self.getTotalTime())
        except: return (self.getPlayerItem().getProperty('runtime') or -1)
            
    def getPlayedTime(self):
        try:    return (self.getTimeLabel('Time') or self.getTime())
        except: return -1
            
    def getRemainingTime(self):
        try:    return self.getPlayerTime() - self.getPlayedTime()
        except: return (self.getTimeLabel('TimeRemaining') or -1)

    def getTimeLabel(self, prop='TimeRemaining'):
        if self.isPlaying(): return timeString2Seconds(getInfoLabel('%s(hh:mm:ss)'%(prop),'Player'))
        return -1

class Monitor(xbmc.Monitor):
    def __init__(self, service=None):
        super(Monitor, self).__init__()
        self.service = service
        self.player  = Player(self)
        
    def log(self, msg, level=xbmc.LOGDEBUG):
        log('%s: %s'%(self.__class__.__name__,msg),level)

    def onSettingsChanged(self):
        refreshDebugSetting()
        if self.service:
            syncWebServer(self.service)
            if hasattr(self.service, 'sync'):
                self.service.sync.refresh_network(force=True)
                if self.service.sync.zeroconf is None and (
                    REAL_SETTINGS.getSettingBool('Sync_Enabled') or REAL_SETTINGS.getSettingBool('WebServer_Enabled')
                ):
                    self.service.sync.start()
                else:
                    self.service.sync.load_manual_peers()

    def _toastIfPlaying(self):
        # queued context work waits silently in the queue otherwise - say so up front
        if self.service and self.service._isPlaying():
            notification(LANGUAGE(32086))
        
    def onNotification(self, sender, method, data):
        self.log("onNotification, sender %s - method: %s  - data: %s" % (sender, method, data))
        if not self.service:
            return
        if sender == ADDON_ID:
            if method.endswith(".RefreshLibrary"):
                # refresh only when ANOTHER instance sent this, and never spam Container.Refresh
                # during playback, fullscreen video, screensaver, scanning, or within cooldown
                payload = json.loads(data) if isinstance(data, str) else (data or {})
                sync = getattr(self.service, 'sync', None)
                local_ips = sync._local_ips if sync else set()
                inst = payload.get('instance')
                if inst:
                    from_self = (inst == self.service.pid)
                else:
                    local_port = sync._local_web_port if sync else 8080
                    from_self = bool(payload.get('ip') in local_ips and (payload.get('port') or 8080) == local_port)
                if from_self:
                    self.log("Refresh originated on this instance - skipping local Container.Refresh")
                else:
                    self.service.requestLocalRefresh()
                self._confirm(data, "RefreshConfirmed")
            elif method.endswith(".WakePeers"):
                if hasattr(self.service, 'sync'):
                    self.service.sync.wake_peers()
            elif method.endswith(".RefreshConfirmed") or method.endswith(".SyncConfirmed"):
                self.log("Peer %s" % method.split('.')[-1])
                if hasattr(self.service, 'sync'):
                    self.service.sync.on_confirm(data)
            elif method.endswith(".ScanLibrary"):
                self._handle_peer_scan(data)
            elif method.endswith(".WatchedUpdate"):
                self._handle_peer_watched(data)
            elif method.endswith(".HealthReport"):
                threading.Thread(target=self.service.healthReport, daemon=True).start()
            elif method.endswith(".RunScraper"):
                if not self.service.isRunning:
                    self.service._que(self.service.runScraper, 2, True)  # True: manual menu run
                    self._toastIfPlaying()
            elif method.endswith(".RunRefresh"):
                self.service._que(self.service.runRefresh, 2, True)  # True: manual menu run
                self._toastIfPlaying()
            elif method.endswith(".RunClean"):
                self.service._que(self.service.runClean, 3, True)  # True: manual menu run
                self._toastIfPlaying()
            elif method.endswith(".RunTexture"):
                self.service._que(self.service.runTexture, 3, True)  # True: manual menu run
                self._toastIfPlaying()
            elif method.endswith(".RunBackup"):
                self.service._que(self.service.runBackup, 3, True)  # True: manual menu run
                self._toastIfPlaying()
            elif method.endswith(".RunMusic"):
                self.service._que(self.service.runMusic, 3, True)  # True: manual menu run
                self._toastIfPlaying()
            elif method.endswith(".RunCacheClean"):
                threading.Thread(target=self.service.runCacheClean, daemon=True).start()
            elif method.endswith(".RunFreeRam"):
                self.service._que(self.service.runRamFree, 3)
                self._toastIfPlaying()
            elif method.endswith(".CleanTVShow"):
                try:
                    tvshowid = int((json.loads(data) if isinstance(data, str) else (data or {})).get('tvshowid', -1))
                    if tvshowid >= 0:
                        self.service._que(self.service.cleanTV, 1, tvshowid, None, True)
                        self._toastIfPlaying()
                except Exception as e: self.log('CleanTVShow error: %s' % e, xbmc.LOGWARNING)
            elif method.endswith(".CleanMovie"):
                try:
                    payload = json.loads(data) if isinstance(data, str) else (data or {})
                    movieid = int(payload.get('movieid', -1))
                    if movieid >= 0:
                        movies = [m for m in (self.service.getMovies() or []) if m.get('movieid') == movieid]
                        if movies:
                            group = next((g for g in self.service._movieDuplicateGroups(self.service.getMovies() or []) if any(m.get('movieid') == movieid for m in g)), movies)
                            self.service._que(self.service.cleanMovies, 1, group, None, True)
                            self._toastIfPlaying()
                except Exception as e: self.log('CleanMovie error: %s' % e, xbmc.LOGWARNING)
            elif method.endswith(".CleanSeason"):
                try:
                    payload = json.loads(data) if isinstance(data, str) else (data or {})
                    tvshowid, season = int(payload.get('tvshowid', -1)), int(payload.get('season', -99))
                    if tvshowid >= 0 and season > -99:
                        self.service._que(self.service.cleanSeason, 1, tvshowid, season)
                        self._toastIfPlaying()
                except Exception as e: self.log('CleanSeason error: %s' % e, xbmc.LOGWARNING)
            elif method.endswith(".WatchSeason"):
                try:
                    payload = json.loads(data) if isinstance(data, str) else (data or {})
                    tvshowid, season, watched = int(payload.get('tvshowid', -1)), int(payload.get('season', -99)), bool(payload.get('watched', True))
                    if tvshowid >= 0 and season > -99:
                        self.service._que(self.service.markWatched, 1, tvshowid, season, watched)
                        self._toastIfPlaying()
                except Exception as e: self.log('WatchSeason error: %s' % e, xbmc.LOGWARNING)
            elif method.endswith(".WatchShow"):
                try:
                    payload = json.loads(data) if isinstance(data, str) else (data or {})
                    tvshowid, watched = int(payload.get('tvshowid', -1)), bool(payload.get('watched', True))
                    if tvshowid >= 0:
                        self.service._que(self.service.markWatched, 1, tvshowid, None, watched)
                        self._toastIfPlaying()
                except Exception as e: self.log('WatchShow error: %s' % e, xbmc.LOGWARNING)
            elif method.endswith(".RemoveMovie"):
                try:
                    movieid = int((json.loads(data) if isinstance(data, str) else (data or {})).get('movieid', -1))
                    if movieid >= 0:
                        self.service._que(self.service.removeMovieEntry, 1, movieid)
                        self._toastIfPlaying()
                except Exception as e: self.log('RemoveMovie error: %s' % e, xbmc.LOGWARNING)
            elif method.endswith(".RemoveEpisode"):
                try:
                    episodeid = int((json.loads(data) if isinstance(data, str) else (data or {})).get('episodeid', -1))
                    if episodeid >= 0:
                        self.service._que(self.service.removeEpisodeEntry, 1, episodeid)
                        self._toastIfPlaying()
                except Exception as e: self.log('RemoveEpisode error: %s' % e, xbmc.LOGWARNING)
            elif method.endswith(".RemoveTVShow"):
                try:
                    tvshowid = int((json.loads(data) if isinstance(data, str) else (data or {})).get('tvshowid', -1))
                    if tvshowid >= 0:
                        self.service._que(self.service.removeShowEntry, 1, tvshowid)
                        self._toastIfPlaying()
                except Exception as e: self.log('RemoveTVShow error: %s' % e, xbmc.LOGWARNING)
            elif method.endswith(".ScanFolder"):
                try:
                    payload = json.loads(data) if isinstance(data, str) else (data or {})
                    path = payload.get('path')
                    if path:
                        if hasattr(self.service, 'sync'): self.service.sync.queue_msg('ScanLibrary', {'path': path})
                        self.service._que(self.service.scrapeDirectory, 2, path, None, False, True)
                except Exception as e: self.log('ScanFolder error: %s' % e, xbmc.LOGWARNING)
        elif method == "VideoLibrary.OnScanStarted":
            self.service._externalScan = (
                not self.service.isRunning and
                getattr(self.service.queue, 'current_task', None) != 'scrapeDirectory' and
                (time.time() - getattr(self.service, '_lastScanFinish', 0)) > 5
            )
            self.service._scanPaths.clear()
            if hasattr(self.service, 'cache'):  # report counts went stale
                try:    self.service.cache.set('healthreport', '', checksum=ADDON_VERSION, json_data=True)
                except Exception: pass
        elif method == "VideoLibrary.OnScanFinished":
            if REAL_SETTINGS.getSettingBool('Clean_OnScanFinished'):
                self.log("Event Intercept -> Library Scan Finished. Injecting optimization pass.")
                self.service._que(self.service.runClean, priority=5)
            if hasattr(self.service, 'sync'):
                if self.service._externalScan:
                    self.service._externalScan = False
                    paths = list(self.service._scanPaths)
                    self.service._scanPaths.clear()
                    if paths:
                        for p in paths:
                            self.service.sync.queue_msg('ScanLibrary', {'path': p})
                    else:
                        self.service.sync.queue_msg('ScanLibrary', {'path': None})
                self.service.sync.request_refresh()  # coalesced - one broadcast per batch, not per scan
        elif method == "VideoLibrary.OnUpdate":
            if hasattr(self.service, 'cache'):  # report counts went stale
                try:    self.service.cache.set('healthreport', '', checksum=ADDON_VERSION, json_data=True)
                except Exception: pass
            if self.service._externalScan:
                self.service._recordScanUpdate(data)
            if hasattr(self.service, '_onLibraryUpdate'):
                self.service._onLibraryUpdate(method, data)
        elif method == "VideoLibrary.OnScanError" and REAL_SETTINGS.getSettingBool('Scan_Retry_On_Error'):
            now = time.time()
            if not self.service.isRunning and (now - self.service._lastScanRetry) > 3600:
                self.service._lastScanRetry = now
                self.log('Scan error detected, re-queuing scraper (cooldown 1h)', xbmc.LOGWARNING)
                self.service._que(self.service.runScraper, 2)

    def _peerTokenSeen(self, token):
        # shared re-ack-no-requeue LRU for peer push tokens (safe resends if acks get lost)
        if not token: return False
        if not getattr(self.service, '_peerTokens', None): self.service._peerTokens = {}
        now = time.time()
        for t, ts in list(self.service._peerTokens.items()):
            if now - ts > 600: self.service._peerTokens.pop(t, None)
        if token in self.service._peerTokens: return True
        self.service._peerTokens[token] = now
        return False

    def _handle_peer_scan(self, data):
        try:
            payload = json.loads(data) if isinstance(data, str) else (data or {})
            token, path = payload.get('token'), payload.get('path')
            origin_token = payload.get('origin_token') or token
            seen = set(payload.get('seen') or [])
            if payload.get('instance'): seen.add(payload.get('instance'))
            if not self.service: return
            if self.service.pid in seen or self._peerTokenSeen(origin_token):
                self._confirm(data, "SyncConfirmed"); return
            if path:
                if not xbmcvfs.exists(path):
                    self.log('Peer scan: path not present locally (%s) - acking without scan' % path, xbmc.LOGWARNING)
                elif self.service._needsScan(path):
                    self.log('Peer scan received (path): %s' % path)
                    self.service._que(self.service.scrapeDirectory, 2, path, None, True)  # True: from_peer
                else:
                    self.log('Peer scan: %s already in library (shared DB) - refreshing UI' % path)
                    self.service.requestLocalRefresh()
            elif REAL_SETTINGS.getSettingBool('Scraper_Enabled') and not self.service.isRunning:
                self.log('Peer scan received (full)')
                self.service._que(self.service.runScraper, 2)
            else:
                self.service.requestLocalRefresh()
            if hasattr(self.service, 'sync'):
                seen.add(self.service.pid)
                self.service.sync.forward_scan(path, origin_token, list(seen), exclude_ip=payload.get('ip'))
            if token: self._confirm(data, "SyncConfirmed")
        except Exception as e:
            self.log('ScanLibrary error: %s' % e, xbmc.LOGWARNING)

    def _handle_peer_watched(self, data):
        try:
            payload = json.loads(data) if isinstance(data, str) else (data or {})
            token = payload.get('token')
            if not self.service: return
            if self._peerTokenSeen(token):
                self._confirm(data, "SyncConfirmed"); return
            items = payload.get('items') or {}
            applied = 0
            try:
                for f, st in items.items():
                    self.service._suppressWatchPush = time.time() + 5  # keep suppression alive across large batches
                    try:
                        # newest-lastplayed-wins: skip only when both sides have lastplayed and local is strictly newer
                        local_lp = sendJSON({"method":"Files.GetFileDetails","params":{"file":f,"media":"video",
                                            "properties":["lastplayed"]}}).get('result',{}).get('filedetails',{}).get('lastplayed')
                        inc_lp = st.get('lastplayed')
                        if local_lp and inc_lp and str(local_lp) > str(inc_lp):
                            self.log('WatchedUpdate: local lastplayed newer, skipping %s' % f)
                            continue
                        params = {"file": f, "media": "video",
                                  "playcount": st.get('playcount', 0),
                                  "lastplayed": st.get('lastplayed'),
                                  "resume": st.get('resume')}
                        if sendJSON({"method":"Files.SetFileDetails","params":params}).get('result') == 'OK':
                            applied += 1
                    except Exception as fe:
                        self.log('WatchedUpdate item failed (%s): %s' % (f, fe), xbmc.LOGWARNING)
            finally:
                if items:
                    self.service._suppressWatchPush = time.time() + 3
            if applied:
                self.log('WatchedUpdate: applied %d/%d from peer' % (applied, len(items)))
                self.service.requestLocalRefresh()
            if token: self._confirm(data, "SyncConfirmed")
        except Exception as e:
            self.log('WatchedUpdate error: %s' % e, xbmc.LOGWARNING)

    def _confirm(self, data, message="RefreshConfirmed"):
        try:
            payload = json.loads(data) if isinstance(data, str) else (data or {})
            cb_ip, cb_port, token = payload.get('ip'), payload.get('port'), payload.get('token')
            if not (cb_ip and token) or cb_ip == '127.0.0.1': return
            port = int(cb_port or 8080)
            if not (1 <= port <= 65535):
                self.log('Rejected %s confirm with invalid port: %s' % (message, cb_port), xbmc.LOGWARNING)
                return
            sync = getattr(self.service, 'sync', None)
            if not sync or not sync.is_known_peer_ip(cb_ip):
                self.log('Rejected %s confirm to untrusted IP: %s' % (message, cb_ip), xbmc.LOGWARNING)
                return
            confirm = {"jsonrpc":"2.0","method":"JSONRPC.NotifyAll",
                       "params":{"sender":ADDON_ID,"message":message,"data":{"token":token}},
                       "id":"kodi.powertoys.sync"}
            url = 'http://%s:%d/jsonrpc' % (cb_ip, port)
            req = authRequest(url, confirm)
            with urllib.request.urlopen(req, timeout=5) as resp:
                resp.read()
            self.log('Confirmed (%s) to %s:%s' % (message, cb_ip, port))
        except Exception as e:
            self.log('Failed to confirm %s: %s' % (message, e), xbmc.LOGWARNING)

class SyncManager:
    SERVICE_TYPE = "_xbmc-jsonrpc-h._tcp.local."
    DEBOUNCE_SECONDS = 15
    REFRESH_QUIET = 15     # seconds with no scan-finished event before a coalesced refresh goes out
    CONFIRM_TIMEOUT = 15
    MAX_RETRIES = 2
    MAX_OUTBOX_FAILS = 10
    OUTBOX_TTL = 7 * 86400

    def __init__(self, service=None):
        self.log('SyncManager.__init__')
        self.service = service
        self.zeroconf = None
        self.browser = None
        self.peers = {}
        self._known_peers = {}   # session roster, survives removeService
        self._entries = []       # durable outbox: [{id, msg, payload, ts, targets:{name:{ip,port,fails,next,sent_ts,token,delivered}}}]
        self._seq = 0
        self._sweeper_stop = threading.Event()
        self._last_broadcast = 0
        self._lock = threading.Lock()
        self._peer_backoff = {}  # (ip, port) -> {'fails': int, 'next': float}
        self._local_ip = self._get_local_ip()
        self._local_ips = self._get_local_ips()
        self._ip_check_ts = time.time()
        self._web_port_cache = (0, 8080)
        self._pending = {}   # token -> {peer, ip, port, ts, retries} (refresh confirm path)
        self._token = 0
        self._refresh_pending = False   # coalesced UI-refresh: batch, don't flicker per scan
        self._last_scan_event = 0

    def log(self, msg, level=xbmc.LOGDEBUG):
        log('SyncManager: %s' % msg, level)

    def start(self):
        if not REAL_SETTINGS.getSettingBool('Sync_Enabled') and not REAL_SETTINGS.getSettingBool('WebServer_Enabled'):
            self.log('Sync_Enabled and WebServer_Enabled are False, not starting')
            return
        self.log('Starting')
        self._load_outbox()
        self.load_manual_peers()
        try:
            self.zeroconf = Zeroconf()
            self.browser = ServiceBrowser(self.zeroconf, self.SERVICE_TYPE, self)
        except Exception as e:
            self.log('Zeroconf init failed: %s' % e, xbmc.LOGWARNING)
            self.zeroconf = None
            self.browser = None
        self._sweeper_stop.clear()
        threading.Thread(target=self._sweep_loop, name='%s.sweeper' % ADDON_ID, daemon=True).start()

    def stop(self):
        self.log('Stopping')
        self._sweeper_stop.set()
        if self.browser:
            self.browser.cancel()
        if self.zeroconf:
            self.zeroconf.close()
        self.save_outbox()

    def addService(self, zeroconf, service_type, name):
        try:
            info = zeroconf.getServiceInfo(service_type, name)
            if not info or not info.getAddress():
                return
            ip = socket.inet_ntoa(info.getAddress())
            port = info.getPort()
            if ip in self._local_ips and port == self._local_web_port:
                self.log('Skipping self: %s:%d' % (ip, port))
                return
            with self._lock:
                self._peer_backoff.pop((ip, port), None)
                if name not in self.peers:
                    self.log('New peer: %s:%d (%s)' % (ip, info.getPort(), info.getServer()))
                self.peers[name] = {"ip": ip, "host": info.getServer(), "port": info.getPort()}
                self._known_peers[name] = {"ip": ip, "host": info.getServer(), "port": info.getPort()}
                # peer (re)appeared: refresh any outbox targets, reset backoff, sweep now
                woken = False
                for e in self._entries:
                    t = e['targets'].get(name)
                    if t and not t['delivered']:
                        t['ip'], t['port'] = ip, info.getPort()
                        t['fails'], t['next'], t['sent_ts'] = 0, 0, None
                        woken = True
            if woken:
                self.log('Peer %s returned, retrying pending sync entries' % name)
                threading.Thread(target=self._sweep, daemon=True).start()
        except Exception as e:
            self.log('addService error: %s' % e, xbmc.LOGWARNING)

    def removeService(self, zeroconf, service_type, name):
        with self._lock:
            if not name.startswith('manual:'):
                self.peers.pop(name, None)  # keep _known_peers roster for durable retries

    def load_manual_peers(self):
        raw = (REAL_SETTINGS.getSetting('Sync_Manual_Peers') or '').replace(';', ',')
        with self._lock:
            for k in [n for n in self.peers if n.startswith('manual:')]:
                self.peers.pop(k, None)
            for item in raw.split(','):
                entry = item.strip()
                if not entry:
                    continue
                if ':' in entry:
                    ip, port_s = entry.rsplit(':', 1)
                    try: port = int(port_s)
                    except ValueError: continue
                else:
                    ip, port = entry, 8080
                ip = ip.strip()
                if not ip or ip in self._local_ips:
                    continue
                name = 'manual:%s:%d' % (ip, port)
                peer = {'ip': ip, 'host': ip, 'port': port, 'manual': True}
                self.peers[name] = peer
                self._known_peers[name] = peer
                self.log('Loaded manual peer: %s:%d' % (ip, port))

    def _get_local_ip(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return "127.0.0.1"

    def _get_local_ips(self):
        ips = {'127.0.0.1', self._local_ip}
        try:
            for res in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                if res[4] and res[4][0]:
                    ips.add(res[4][0])
        except Exception:
            pass
        return ips

    def is_known_peer_ip(self, ip):
        try:
            addr = ipaddress.ip_address(str(ip))
        except ValueError:
            return False
        if addr.version != 4 or addr.is_loopback or addr.is_unspecified or addr.is_multicast:
            return False
        with self._lock:
            if any(str(p.get('ip')) == str(ip) for p in list(self.peers.values()) + list(self._known_peers.values())):
                return True
        return addr.is_private

    def refresh_network(self, force=False):
        now = time.time()
        if not force and self._local_ip != '127.0.0.1' and (now - self._ip_check_ts) < 300:
            return self._local_ip
        self._ip_check_ts = now
        ip = self._get_local_ip()
        if ip != self._local_ip:
            self.log('Local IP updated: %s -> %s' % (self._local_ip, ip))
            self._local_ip = ip
        self._local_ips = self._get_local_ips()
        return self._local_ip

    @property
    def _local_web_port(self):
        now = time.time()
        ts, port = self._web_port_cache
        if now - ts < 300:
            return port
        try:
            port = sendJSON({"method":"Settings.GetSettingValue","params":{"setting":"services.webserverport"}}).get('result',{}).get('value', 8080) or 8080
        except Exception:
            port = 8080
        self._web_port_cache = (now, port)
        return port

    # ── durable outbox (ScanLibrary / WatchedUpdate) ────────────────────
    def queue_msg(self, msg, payload):
        if not REAL_SETTINGS.getSettingBool('Sync_Enabled'):
            return
        new_entry = True
        with self._lock:
            if msg == 'ScanLibrary':
                path = (payload or {}).get('path')
                for e in self._entries:
                    if e['msg'] == msg and (e['payload'] or {}).get('path') == path and any(not t['delivered'] for t in e['targets'].values()):
                        return  # exact duplicate still pending
            elif msg == 'WatchedUpdate':
                # batch merge: fold into the pending entry; new eid + reset targets so the
                # union is (re)sent under fresh tokens - applies are idempotent, stale acks no-op
                for e in self._entries:
                    if e['msg'] == msg and any(not t['delivered'] for t in e['targets'].values()):
                        e['payload'].setdefault('items', {}).update((payload or {}).get('items') or {})
                        self._seq += 1
                        e['id'] = self._seq
                        for name, t in e['targets'].items():
                            t.update({'token': 'sync:%d:%s' % (e['id'], name), 'sent_ts': None,
                                      'next': 0, 'fails': 0, 'delivered': False})
                        new_entry = False
                        break
            if new_entry:
                if not self._known_peers:
                    self.log('queue_msg: no known peers, dropping %s %s' % (msg, payload), xbmc.LOGDEBUG)
                    return
                self._seq += 1
                eid = self._seq
                targets = {}
                for name, peer in self._known_peers.items():
                    if name not in self.peers and self._peer_backoff.get((peer['ip'], peer['port']), {}).get('fails', 0) >= 5:
                        continue
                    token = 'sync:%d:%s' % (eid, name)
                    targets[name] = {'ip': peer['ip'], 'port': peer['port'], 'fails': 0, 'next': 0, 'sent_ts': None, 'token': token, 'delivered': False}
                self._entries.append({'id': eid, 'msg': msg, 'payload': payload, 'ts': time.time(), 'targets': targets})
                while len(self._entries) > 250:  # FIFO cap, oldest undelivered shed first
                    self._entries.pop(0)
                self.log('Queued %s to %d peers (payload=%s)' % (msg, len(targets), payload))
        self.save_outbox()
        threading.Thread(target=self._sweep, daemon=True).start()

    def forward_scan(self, path, origin_token, seen, exclude_ip=None):
        # Forward a received ScanLibrary downstream to other peers that haven't seen it
        if not REAL_SETTINGS.getSettingBool('Sync_Enabled'):
            return
        with self._lock:
            has_other_peers = any(p.get('ip') != exclude_ip for p in self._known_peers.values())
        if not has_other_peers:
            return
        self.queue_msg('ScanLibrary', {'path': path, 'origin_token': origin_token, 'seen': seen})

    def _sweep_loop(self):
        while not self._sweeper_stop.is_set() and not (self.service and self.service.monitor.abortRequested()):
            wait_s = 30 if self._entries else 60
            if self._sweeper_stop.wait(wait_s): break
            if not self._entries:
                continue
            try:
                if REAL_SETTINGS.getSettingBool('Sync_Enabled'):
                    self._sweep()
            except Exception as e:
                self.log('sweep error: %s' % e, xbmc.LOGWARNING)

    def _sweep(self):
        now = time.time()
        if not REAL_SETTINGS.getSettingBool('Sync_Enabled'):
            return
        self.refresh_network()
        with self._lock:
            entries = list(self._entries)
        done = False
        for e in entries:
            if now - e.get('ts', now) > self.OUTBOX_TTL:
                with self._lock:
                    if e in self._entries:
                        self._entries.remove(e)
                        done = True
                self.log('Entry %d (%s) expired TTL, dropping' % (e['id'], e['msg']))
                continue
            all_done = True
            for name, t in list(e['targets'].items()):
                if t['delivered']:
                    continue
                if t['fails'] >= self.MAX_OUTBOX_FAILS:
                    t['delivered'] = True
                    self.log('Giving up on %s for entry %d (%s) after %d failures' % (name, e['id'], e['msg'], t['fails']), xbmc.LOGWARNING)
                    continue
                all_done = False
                if now < t['next'] or now < self._peer_backoff.get((t['ip'], t['port']), {}).get('next', 0):
                    continue
                if t['sent_ts'] and now - t['sent_ts'] <= self.CONFIRM_TIMEOUT:
                    continue  # awaiting ack
                if t['sent_ts']:  # ack timed out -> resend with backoff
                    t['fails'] += 1
                    if t['fails'] >= self.MAX_OUTBOX_FAILS:
                        t['delivered'] = True
                        all_done = all(x['delivered'] for x in e['targets'].values())
                        self.log('Giving up on %s for entry %d (%s) after %d ack timeouts' % (name, e['id'], e['msg'], t['fails']), xbmc.LOGWARNING)
                        continue
                    t['next'] = now + min(15 * (2 ** min(t['fails'], 6)), 900)
                    t['sent_ts'] = None
                    self.log('No ack from %s for entry %d, retry %d in %ds' % (name, e['id'], t['fails'], int(t['next'] - now)))
                threading.Thread(target=self._deliver, args=(e['id'], e['msg'], e['payload'], name, t), daemon=True).start()
            if all_done and e['targets']:
                with self._lock:
                    if e in self._entries:
                        self._entries.remove(e)
                        done = True
                self.log('Entry %d (%s) fully delivered, dropping' % (e['id'], e['msg']))
        if done:
            self.save_outbox()

    def _deliver(self, eid, msg, payload, name, t):
        try:
            data = dict(payload or {})
            data.update({'ip': self.refresh_network(), 'port': self._local_web_port, 'token': t['token'],
                         'instance': self.service.pid if self.service else ''})
            cmd = {"jsonrpc":"2.0","method":"JSONRPC.NotifyAll",
                   "params":{"sender":ADDON_ID,"message":msg,"data":data},
                   "id":"kodi.powertoys.sync"}
            url = 'http://%s:%d/jsonrpc' % (t['ip'], t['port'])
            req = authRequest(url, cmd)
            with urllib.request.urlopen(req, timeout=5) as resp:
                resp.read()
            with self._lock:
                t['sent_ts'] = time.time()
                self._peer_backoff.pop((t['ip'], t['port']), None)
            self.log('%s sent to %s:%s, awaiting confirm (token %s)' % (msg, t['ip'], t['port'], t['token']))
        except Exception as e:
            now = time.time()
            with self._lock:
                t['fails'] += 1
                t['next'] = now + min(60 * (2 ** min(t['fails'] - 1, 5)), 1800)
                t['sent_ts'] = None
                ep = (t['ip'], t['port'])
                bp = self._peer_backoff.setdefault(ep, {'fails': 0, 'next': 0})
                bp['fails'] += 1
                bp['next'] = now + min(60 * (2 ** min(bp['fails'] - 1, 5)), 1800)
                pfails = bp['fails']
            self.log('Deliver %s to %s failed: %s' % (msg, name, e), xbmc.LOGWARNING if pfails <= 2 else xbmc.LOGDEBUG)
            if t['fails'] == 1:  # first failure -> peer may be asleep, try waking it once per entry
                threading.Thread(target=self._wake_once, daemon=True).start()

    def _wake_once(self):
        now = time.time()
        with self._lock:
            if now - getattr(self, '_last_wake', 0) < 60:
                return
            self._last_wake = now
        self.wake_peers()

    def on_confirm(self, data):
        try:
            payload = json.loads(data) if isinstance(data, str) else (data or {})
            token = payload.get('token')
            with self._lock:
                entry = self._pending.pop(token, None)  # legacy refresh confirm path
                if not entry:
                    for e in self._entries:
                        t = e['targets'].get(token.split(':', 2)[-1]) if token and token.startswith('sync:') else None
                        if t and t['token'] == token:
                            t['delivered'] = True
                            t['sent_ts'] = None
                            self.log('Confirmed %s entry %d by %s' % (e['msg'], e['id'], token.split(':', 2)[-1]))
                            break
            if entry:
                self.log('Refresh confirmed by %s (%s:%d)' % (entry['peer'], entry['ip'], entry['port']))
        except Exception as e:
            self.log('on_confirm error: %s' % e, xbmc.LOGWARNING)

    def save_outbox(self):
        try:
            if not self.service: return
            with self._lock:
                slim = [{'id': e['id'], 'msg': e['msg'], 'payload': e['payload'], 'ts': e['ts'],
                         'targets': {n: {'ip': t['ip'], 'port': t['port'], 'token': t['token']} for n, t in e['targets'].items() if not t['delivered']}}
                        for e in self._entries]
                slim = [e for e in slim if e['targets']]
            self.service.cache.set('syncoutbox', json.dumps(slim), ADDON_VERSION, json_data=True)
        except Exception as e:
            self.log('save_outbox error: %s' % e, xbmc.LOGWARNING)

    def _load_outbox(self):
        try:
            if not self.service: return
            raw = self.service.cache.get('syncoutbox', checksum=ADDON_VERSION, json_data=True)
            if isinstance(raw, str): raw = json.loads(raw)
            for e in (raw or []):
                targets = {n: dict(t, fails=0, next=0, sent_ts=None, delivered=False) for n, t in (e.get('targets') or {}).items()}
                if targets:
                    self._entries.append({'id': e['id'], 'msg': e['msg'], 'payload': e.get('payload'), 'ts': e.get('ts', time.time()), 'targets': targets})
                    self._seq = max(self._seq, e['id'])
            if self._entries:
                self.log('Restored %d undelivered sync entries' % len(self._entries))
        except Exception as e:
            self.log('_load_outbox error: %s' % e, xbmc.LOGWARNING)

    def request_refresh(self):
        # a scan just finished - remember it; maybe_broadcast sends ONE refresh
        # once the whole batch goes quiet instead of flickering per directory
        self._refresh_pending = True
        self._last_scan_event = time.time()

    def maybe_broadcast(self):
        # fire the coalesced refresh when: quiet since the last scan-finished event,
        # nothing scanning, and no scrape work still queued or actively running
        if not self._refresh_pending or not REAL_SETTINGS.getSettingBool('Sync_Enabled'):
            return
        if time.time() - self._last_scan_event < self.REFRESH_QUIET:
            return
        if isScanning():
            return
        if self.service:
            if self.service.isRunning or self.service._tasks.get('scrapeDirectory'):
                return
            if getattr(self.service.queue, 'current_task', None) == 'scrapeDirectory':
                return
            try:
                if any(name == 'scrapeDirectory' for name, _args in self.service.queue.snapshot()):
                    return
            except Exception:
                pass
        self._refresh_pending = False
        self.broadcast_refresh()

    def broadcast_refresh(self):
        if not REAL_SETTINGS.getSettingBool('Sync_Enabled'):
            return
        with self._lock:
            has_peers = bool(self.peers)
        if not has_peers:
            return
        now = time.time()
        if now - self._last_broadcast < self.DEBOUNCE_SECONDS:
            self.log('Debounce: skipping refresh (last broadcast %.1fs ago)' % (now - self._last_broadcast))
            return
        self._last_broadcast = now
        self._retry_stale()
        self.log('Broadcasting refresh to %d peers (%d pending)' % (len(self.peers), len(self._pending)))
        threading.Thread(target=self._broadcast_loop, daemon=True).start()

    def wake_peers(self):
        # Wake-on-LAN: broadcast magic packets for every configured MAC (stdlib only)
        macs = [m.strip() for m in (REAL_SETTINGS.getSetting('Sync_Wake_MACs') or '').replace(';', ',').split(',') if m.strip()]
        if not macs:
            self.log('wake_peers: no MACs configured', xbmc.LOGDEBUG)
            return 0
        sent = 0
        for mac in macs:
            try:
                raw = bytes.fromhex(mac.replace(':', '').replace('-', ''))
                if len(raw) != 6: continue
                pkt = b'\xff' * 6 + raw * 16
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                s.sendto(pkt, ('255.255.255.255', 9))
                s.close()
                sent += 1
                self.log('WOL magic packet sent for %s' % mac)
            except Exception as e:
                self.log('WOL failed for %s: %s' % (mac, e), xbmc.LOGWARNING)
        return sent

    def _broadcast_loop(self):
        seen_endpoints = set()
        with self._lock:
            peers = list(self.peers.items())
            pending_peers = {e['peer'] for e in self._pending.values()}
        for name, peer in peers:
            endpoint = (peer['ip'], peer['port'])
            if name in pending_peers or endpoint in seen_endpoints:
                continue
            seen_endpoints.add(endpoint)
            self._send_refresh(name, peer['ip'], peer['port'])

    def _send_refresh(self, name, ip, port, retries=0):
        self._token += 1
        token = '%s:%d:%d' % (ip, port, self._token)
        try:
            cmd = {"jsonrpc":"2.0","method":"JSONRPC.NotifyAll",
                   "params":{"sender":ADDON_ID,"message":"RefreshLibrary",
                             "data":{"ip":self.refresh_network(),"port":self._local_web_port,"token":token,
                                     "instance":self.service.pid if self.service else ""}},
                   "id":"kodi.powertoys.sync"}
            url = 'http://%s:%d/jsonrpc' % (ip, port)
            req = authRequest(url, cmd)
            with urllib.request.urlopen(req, timeout=5) as resp:
                resp.read()
            with self._lock:
                self._pending[token] = {'peer':name,'ip':ip,'port':port,'ts':time.time(),'retries':retries}
            self.log('Refresh sent to %s:%d, awaiting confirm (token %s)' % (ip, port, token))
        except Exception as e:
            self.log('Failed to send refresh to %s:%d: %s' % (ip, port, e), xbmc.LOGWARNING)
            with self._lock:
                self._pending[token] = {'peer':name,'ip':ip,'port':port,'ts':time.time(),'retries':retries + 1}

    def _retry_stale(self):
        now = time.time()
        with self._lock:
            stale = [t for t, e in self._pending.items() if now - e['ts'] > self.CONFIRM_TIMEOUT]
        for token in stale:
            with self._lock:
                entry = self._pending.pop(token, None)
            if not entry: continue
            if entry['retries'] >= self.MAX_RETRIES:
                self.log('Giving up on %s after %d retries' % (entry['peer'], entry['retries']))
            else:
                self.log('Retrying %s (attempt %d)' % (entry['peer'], entry['retries']+1))
                self._send_refresh(entry['peer'], entry['ip'], entry['port'], entry['retries'] + 1)

class Service(object):
    cache = SimpleCache()
    cache.enable_mem_cache = False
    
    def __init__(self):
        self.isRunning  = False
        self._playing   = False
        self.monitor  = Monitor(self)
        self.player   = self.monitor.player
        self.queue    = CustomQueue(service=self)
        self.sync     = SyncManager(self)
        self.pid      = "%s_%s" % (platform.node(), os.getpid())
        self.wait     = REAL_SETTINGS.getSettingInt('Start_Delay')
        self._tasks   = self._load()
        self._warned  = set()
        self._lastScanRetry = 0
        self._peerTokens = {}
        self._shareState = {}
        self._lastShareCheck = 0
        self._suppressWatchPush = 0  # deadline; set when applying a remote watched update
        self._nextRun = {}           # in-memory schedule cache so _chkUpdate avoids SQLite hits every 5s
        self._lastContainerRefresh = 0
        self._pendingLocalRefresh = False
        self._sourceCache = {}       # root_share -> (ts, up) to avoid redundant SMB/NFS stats
        self._externalScan = False
        self._scanPaths = set()
        self._recentScans = {}       # pathKey -> ts cooldown to prevent scan loops
        self._lastScanFinish = 0
        self._lastScheduledJob = 0

    def log(self, msg, level=xbmc.LOGDEBUG):
        log('%s: %s'%(self.__class__.__name__,msg),level)

    def _load(self):
        _tasks = {}
        _raw   = (self.cache.get('tasks', checksum=ADDON_VERSION, json_data=True) or dict())
        if isinstance(_raw, str):
            try:              _raw = json.loads(_raw)
            except Exception: _raw = dict()
        for k, v in list(_raw.items()):
            if k in ['scrapeDirectory', 'cleanTV', 'refreshTVshow', 'refreshMovie']:
                _tasks[k] = set(tuple(x) if isinstance(x, list) else x for x in v)
            else:
                _tasks[k] = list(v)
        for k in ['scrapeDirectory', 'cleanTV', 'refreshTVshow', 'refreshMovie']:
            _tasks.setdefault(k, set())
        _tasks.setdefault('cleanMovies', list())
        self.log('_load tasks = %s'%(dict([(key,len(value)) for key, value in list(_tasks.items())])))
        return _tasks
        

    def _que(self, func, priority=3, *args, **kwargs):
        self.log('_que, priority = %s, func = %s, args = %s, kwargs = %s' % (priority,func.__name__, args, kwargs))
        self.queue.push((func, args, kwargs), priority)

    def _start(self):
        self.log('_start, wait = %s'%(self.wait))
        self.monitor.waitForAbort(self.wait)
        self._detectSources()
        self.sync.start()
        if REAL_SETTINGS.getSettingBool('WebServer_Enabled'):
            startWebServer(self)
        try:
            while not self.monitor.abortRequested():
                interval = 15.0 if self._isPlaying() else 5.0
                if    self.monitor.waitForAbort(interval): break
                else: self._run()
        finally:
            # always run the stop sequence, even if _run raised - every thread
            # below is a daemon, but orderly teardown also persists the outbox/tasks
            self.queue._wake.set()
            stopWebServer()
            self.sync.stop()
            self._save()
            # break Service <-> Monitor <-> Player cycles so Kodi frees SWIG C++ objects cleanly
            if getattr(self, 'player', None):
                self.player.playingItem = None
                self.player.monitor = None
                self.player.service = None
            if getattr(self, 'monitor', None):
                self.monitor.player = None
                self.monitor.service = None
            self.sync.service = None
            self.queue.service = None
            self.queue.monitor = None

    def _detectSources(self):
        if REAL_SETTINGS.getSetting('Scraper_TV_Folder') and REAL_SETTINGS.getSetting('Scraper_Movie_Folder'): return
        sources = sendJSON({"method":"Files.GetSources","params":{"media":"video"}}).get('result',{}).get('sources',[])
        self.log('_detectSources, kodi video sources = %s' % [(s.get('label'),s.get('file')) for s in sources])
        tv_kw, movie_kw = ('tv','show','series','season'), ('movie','film')
        tv_found, mv_found = [], []
        for src in sources:
            label = (src.get('label') or '').lower()
            path  = (src.get('file')  or '').lower()
            text  = '%s %s' % (label, path)
            fpath = src.get('file', '')
            if not fpath: continue
            if any(k in text for k in tv_kw) and not any(k in text for k in movie_kw):
                tv_found.append(fpath)
            elif any(k in text for k in movie_kw) and not any(k in text for k in tv_kw):
                mv_found.append(fpath)
        if not REAL_SETTINGS.getSetting('Scraper_TV_Folder') and tv_found:
            REAL_SETTINGS.setSetting('Scraper_TV_Folder', '|'.join(tv_found))
            self.log('_detectSources, set TV sources: %s' % tv_found)
        if not REAL_SETTINGS.getSetting('Scraper_Movie_Folder') and mv_found:
            REAL_SETTINGS.setSetting('Scraper_Movie_Folder', '|'.join(mv_found))
            self.log('_detectSources, set movie sources: %s' % mv_found)

    def _save(self):
        existing_groups = {
            frozenset(m.get('movieid') for m in g if isinstance(m, dict) and m.get('movieid') is not None)
            for g in (self._tasks.get('cleanMovies') or []) if isinstance(g, list)
        }
        for func_name, args in self.queue.snapshot():
            if   func_name == 'scrapeDirectory': self._tasks.setdefault('scrapeDirectory',set()).add(args[0])
            elif func_name == 'cleanTV':         self._tasks.setdefault('cleanTV',set()).add(args[0])
            elif func_name == 'cleanMovies' and isinstance(args[0], list):
                gkey = frozenset(m.get('movieid') for m in args[0] if isinstance(m, dict) and m.get('movieid') is not None)
                if gkey and gkey not in existing_groups:
                    existing_groups.add(gkey)
                    self._tasks.setdefault('cleanMovies',list()).append(args[0])
            elif func_name == 'refreshTVshow':   self._tasks.setdefault('refreshTVshow',set()).add(tuple(args))
            elif func_name == 'refreshMovie':    self._tasks.setdefault('refreshMovie',set()).add(tuple(args))
        self.log('_save tasks = %s'%(dict([(key,len(value)) for key, value in list(self._tasks.items())])))
        _tasks = {}
        for k, v in list(self._tasks.items()): _tasks[k] = list(v)
        self.cache.set('tasks', json.dumps(_tasks, default=list), checksum=ADDON_VERSION, expiration=datetime.timedelta(days=28), json_data=True)
            
    def _isPlaying(self):
        if REAL_SETTINGS.getSettingBool('Run_Playing'):
            return False
        return self._playing or isPlaying()

    def requestLocalRefresh(self):
        # Coalesced, playback-safe, cooldown-gated Container.Refresh
        if (self._isPlaying() or isScanning() or
                xbmc.getCondVisibility('Window.IsActive(fullscreenvideo)') or
                xbmc.getCondVisibility('System.ScreenSaverActive')):
            self._pendingLocalRefresh = True
            self.log('Deferring Container.Refresh (playing, scanning, or screensaver active)')
            return
        self._pendingLocalRefresh = False
        now = time.time()
        if now - self._lastContainerRefresh < 30:
            self.log('Skipping Container.Refresh (cooldown %.1fs remaining)' % (30 - (now - self._lastContainerRefresh)))
            return
        self._lastContainerRefresh = now
        self.log('Executing Container.Refresh')
        xbmc.executebuiltin("Container.Refresh")

    def _chkIdle(self):
        if REAL_SETTINGS.getSettingBool('Run_Idling'): return int(xbmc.getGlobalIdleTime() or '0') > self.wait
        return True
        
    @contextmanager
    def _chkUpdate(self, func, days=1, nextrun=None, *args, **kwargs):
        fname = func.__name__
        if nextrun is not None:
            nxrun = nextrun
        else:
            if fname not in self._nextRun:
                self._nextRun[fname] = (self.cache.get(fname) or 0)
            nxrun = self._nextRun[fname]
        epoch    = int(time.time())
        runevery = days * 86400
        if epoch >= nxrun:
            finished = False
            try: 
                finished = func(*args, **kwargs)
            except Exception as e: 
                self.log('_chkUpdate, failed! %s'%(e), xbmc.LOGERROR)
            finally:
                if finished: 
                    nxt = epoch + runevery
                    self._nextRun[fname] = nxt
                    self.log('_chkUpdate, func = %s, next run in %s days, finished = %s' % (fname, days, finished))
                    self.cache.set(fname, nxt, checksum=ADDON_VERSION, expiration=datetime.timedelta(days=28))
                else:
                    # Back off 15 minutes on failure instead of retrying every 5s
                    self._nextRun[fname] = epoch + 900
        yield
         
    def _pauseWhilePlaying(self):
        if not self._isPlaying(): return True
        self.log('_pauseWhilePlaying, playback started - holding...')
        while self._isPlaying() and not self.monitor.abortRequested():
            if self.monitor.waitForAbort(5.0): return False
        self.log('_pauseWhilePlaying, playback stopped - resuming...')
        return True

    def _yieldForUI(self, manual=False):
        if manual:
            return not self.monitor.abortRequested()
        if not self._pauseWhilePlaying():
            return False
        try:
            idle = int(xbmc.getGlobalIdleTime() or '999')
        except (TypeError, ValueError):
            idle = 999
        return not self.monitor.waitForAbort(2.0 if idle < 10 else 0.05)

    def _recordScanUpdate(self, data):
        try:
            payload = json.loads(data) if isinstance(data, str) else (data or {})
            item = payload.get('item') or {}
            dbtype, dbid = item.get('type'), item.get('id')
            if dbtype not in ('movie', 'episode') or not dbid:
                return
            method, key = (('VideoLibrary.GetMovieDetails', 'movieid') if dbtype == 'movie'
                           else ('VideoLibrary.GetEpisodeDetails', 'episodeid'))
            d = sendJSON({"method": method, "params": {key: dbid, "properties": ["file"]}}).get('result', {})
            d = d.get('movie') or d.get('episode') or {}
            fpath = d.get('file')
            if fpath:
                self._scanPaths.add(self._directoryPath(fpath))
        except Exception as e:
            self.log('_recordScanUpdate: %s' % e, xbmc.LOGDEBUG)

    def _onLibraryUpdate(self, method, data):
        # manual mark-watched (context/skin) -> push fresh state; suppressed right after
        # we ourselves applied a remote update (breaks A->B->A ping-pong)
        try:
            if not REAL_SETTINGS.getSettingBool('Sync_Enabled'): return
            if time.time() < self._suppressWatchPush: return
            if isScanning(): return  # scan-driven adds aren't watched changes
            if self.isRunning: return  # our own refresh/scraper pass fires OnUpdate per item - not user intent
            payload = json.loads(data) if isinstance(data, str) else (data or {})
            changed = payload.get('changedfields')
            if changed is not None and not any(('playcount' in str(c) or 'lastplayed' in str(c) or 'resume' in str(c)) for c in changed):
                return
            item = payload.get('item') or {}
            dbtype, dbid = item.get('type'), item.get('id')
            if dbtype not in ('movie', 'episode') or not dbid: return
            method, key = (('VideoLibrary.GetMovieDetails', 'movieid') if dbtype == 'movie'
                           else ('VideoLibrary.GetEpisodeDetails', 'episodeid'))
            d = sendJSON({"method": method, "params": {key: dbid,
                          "properties": ["playcount", "lastplayed", "resume", "file"]}}).get('result', {})
            d = d.get('movie') or d.get('episode') or {}
            f = d.get('file')
            if f:
                self.sync.queue_msg('WatchedUpdate', {'items': {f: {
                    'playcount': d.get('playcount', 0),
                    'lastplayed': d.get('lastplayed'),
                    'resume': d.get('resume')}}})
        except Exception as e:
            self.log('_onLibraryUpdate: %s' % e, xbmc.LOGWARNING)

    def _run(self):
        self.sync.maybe_broadcast()   # flush coalesced UI-refresh; runs pre-gates on purpose
        if self._pendingLocalRefresh:
            self.requestLocalRefresh()
        if self._isPlaying():
            return
        self._watchShares()
        if isScanning():
            return
        if not self._chkIdle():
            return
        BATCH_LIMIT = 5
        queued = len(self.queue.snapshot())
        if queued >= BATCH_LIMIT:
            return
        budget = BATCH_LIMIT - queued
        if self._tasks.get('scrapeDirectory'):
            while self._tasks.get('scrapeDirectory') and budget > 0:
                self._que(self.scrapeDirectory, 2, self._tasks.get('scrapeDirectory').pop())
                budget -= 1
        elif self._tasks.get('cleanTV'):
            while self._tasks.get('cleanTV') and budget > 0:
                self._que(self.cleanTV, 3, self._tasks.get('cleanTV').pop())
                budget -= 1
        elif self._tasks.get('cleanMovies'):
            while self._tasks.get('cleanMovies') and budget > 0:
                self._que(self.cleanMovies, 3, self._tasks.get('cleanMovies').pop(0))
                budget -= 1
        elif self._tasks.get('refreshTVshow'):
            while self._tasks.get('refreshTVshow') and budget > 0:
                self._que(self.refreshTVshow, 4, *self._tasks.get('refreshTVshow').pop())
                budget -= 1
        elif self._tasks.get('refreshMovie'):
            while self._tasks.get('refreshMovie') and budget > 0:
                self._que(self.refreshMovie, 4, *self._tasks.get('refreshMovie').pop())
                budget -= 1
        elif not self.isRunning and (time.time() - self._lastScheduledJob) >= 60:
            self.isRunning = True
            try:
                hrs = REAL_SETTINGS.getSettingInt('Scraper_Interval_HOURS')
                scraper_days = (hrs / 24.0) if hrs > 0 else REAL_SETTINGS.getSettingInt('Scraper_Interval_DAYS')
                jobs = (
                    ('Scraper_Enabled', self.runScraper, scraper_days),
                    ('Refresh_Enabled', self.runRefresh, REAL_SETTINGS.getSettingInt('Refresh_Interval_DAYS')),
                    ('Backup_Enabled', self.runBackup, REAL_SETTINGS.getSettingInt('Backup_Interval_DAYS')),
                    ('Texture_Enabled', self.runTexture, REAL_SETTINGS.getSettingInt('Texture_Interval_DAYS')),
                    ('Music_Enabled', self.runMusic, REAL_SETTINGS.getSettingInt('Music_Interval_DAYS')),
                    ('FreeRam_Enabled', self.runRamFree, REAL_SETTINGS.getSettingInt('FreeRam_Interval_HOURS') / 24.0),
                )
                epoch = int(time.time())
                for setting, func, days in jobs:
                    if self._isPlaying():
                        break
                    if not REAL_SETTINGS.getSettingBool(setting):
                        continue
                    fname = func.__name__
                    if fname not in self._nextRun:
                        self._nextRun[fname] = (self.cache.get(fname) or 0)
                    if epoch >= self._nextRun[fname]:
                        with self._chkUpdate(func, days): pass
                        self._lastScheduledJob = time.time()
                        break  # one scheduled job per cycle so catch-up never floods Kodi
            finally:
                self.isRunning = False
   
    def getDirectory(self, path):
        return getDirectory(path)
    
    @cacheit(expiration=datetime.timedelta(minutes=5))
    def getTVshows(self):
        return getTVshows()
    
    @cacheit(expiration=datetime.timedelta(minutes=5))
    def getMovies(self):
        return getMovies()
    
    @cacheit(expiration=datetime.timedelta(minutes=5))
    def getEpisodes(self, tvshowid):
        return getEpisodes(tvshowid)

    def scrapeDirectory(self, path, show_dialog=None, from_peer=False, force=False):
        if not path or path.lower().startswith(('sources://', 'videodb://', 'library://', 'plugin://', 'addons://', 'special://')):
            self.log('scrapeDirectory, skipping virtual/invalid path [%s]' % (path), xbmc.LOGWARNING)
            return
        if not force and self._isPlaying():
            self.log('scrapeDirectory, skipping while playing [%s]' % path)
            return
        pkey = self._pathKey(path)
        now = time.time()
        if not force and pkey in self._recentScans and (now - self._recentScans[pkey]) < 1800:
            self.log('scrapeDirectory, cooldown active for [%s]' % path)
            return
        self._recentScans[pkey] = now
        if len(self._recentScans) > 500:
            cutoff = now - 1800
            self._recentScans = {k: v for k, v in self._recentScans.items() if v >= cutoff}
        if not from_peer and hasattr(self, 'sync'):
            self.sync.queue_msg('ScanLibrary', {'path': path})
        if show_dialog is None: show_dialog = REAL_SETTINGS.getSettingBool('Scraper_Show_Dialog')
        self.log('scrapeDirectory, scraping [%s]'%(path))
        if sendJSON({"method":"VideoLibrary.Scan","params":{"directory":path,"showdialogs":show_dialog}}).get('result') == "OK":
            if self.monitor.waitForAbort(0.5): return  # give Kodi a moment to enter scanning state
            waited = 0.0
            while not self.monitor.abortRequested():
                if   self.monitor.waitForAbort(1.0): break
                elif self._isPlaying(): break
                elif isScanning():
                    waited += 1.0
                    if waited >= 600:  # a wedged scan must not deadlock the task queue forever
                        self.log('scrapeDirectory, scanner still busy after 10min - moving on', xbmc.LOGWARNING)
                        break
                    self.log('scrapeDirectory, waiting for scraper to finish...')
                else: break
        self._lastScanFinish = time.time()
        self.log('scrapeDirectory, finished!')

    def _expandMultipath(self, path):
        if not path or not path.lower().startswith('multipath://'):
            return [path] if path else []
        from urllib.parse import unquote
        inner = path[len('multipath://'):].strip('/')
        return [unquote(part) for part in inner.split('/') if part]

    def _sourcePaths(self, setting_id):
        raw = (REAL_SETTINGS.getSetting(setting_id) or '').replace('|', ',')
        paths = []
        for p in raw.split(','):
            p = p.strip()
            if p:
                paths.extend(self._expandMultipath(p))
        return paths

    def runScraper(self, manual=False):
        # manual=True (menu) shows a busy dialog; scheduled/retry runs stay silent in the background
        pDialog = xbmcgui.DialogProgressBG()
        if manual: pDialog.create(ADDON_NAME, 'Scraping library...')
        try:
            tv_paths = self._sourcePaths('Scraper_TV_Folder')
            mv_paths = self._sourcePaths('Scraper_Movie_Folder')
            if not (tv_paths or mv_paths):
                self.log('runScraper, no TV or Movie source paths configured', xbmc.LOGWARNING)
                if manual:
                    notification('No TV or Movie source folders configured in settings', icon=xbmcgui.NOTIFICATION_WARNING)
                return False
            shows  = getTVshows() or []
            movies = getMovies()  or []
            if manual: pDialog.update(message='Scanning TV sources...')
            tv_res = [self.scrapeTV(p, shows, manual=manual) for p in tv_paths]
            if manual: pDialog.update(message='Scanning movie sources...')
            mv_res = [self.scrapeMovies(p, movies, manual=manual) for p in mv_paths]
            tv = all(tv_res) if tv_res else False
            mv = all(mv_res) if mv_res else False
            result = (tv or not tv_paths) and (mv or not mv_paths) and bool(tv_paths or mv_paths)
            if result: notification(LANGUAGE(32024))
            return result
        except Exception as e:
            self.log('runScraper, Scan failed! %s'%(e), xbmc.LOGERROR)
            notification(LANGUAGE(32009))
            return False
        finally:
            if manual: pDialog.close()

    def scrapeTV(self, path, shows=[], includeEpisodes=None, manual=False):
        if not path or not xbmcvfs.exists(path):
            self.log('scrapeTV, path not accessible: %s' % path, xbmc.LOGWARNING)
            return False
        if includeEpisodes is None: includeEpisodes = REAL_SETTINGS.getSettingBool('Refresh_Include_Episodes')
        files = (self.getDirectory(path) or [])
        if len(files) > 0:
            self.log('scrapeTV path = %s, files = %s'%(path,len(files)))
            items = {self._pathKey(show['file']): show for show in shows if show.get('file')}
            random.shuffle(files)
            for file in files:
                if not self._yieldForUI(manual): return False  # not bare return - runScraper does tv & movies
                elif file.get('filetype') != 'directory': continue
                elif (file.get('label') or '').lower() in ('.actors', 'extrafanart', 'extrathumbs'): continue
                fpath = file.get('file')
                if not fpath: continue
                pkey = self._pathKey(fpath)
                if pkey not in items:
                    self._tasks.setdefault('scrapeDirectory',set()).add(fpath)
                else:
                    # Check existing show folder for new episodes/seasons not yet in Kodi's DB
                    show = items[pkey]
                    known_tv = {pkey} | {self._pathKey(e.get('file')) for e in (getEpisodes(show.get('tvshowid')) or [])}
                    if self._unknownMedia(fpath, known_tv, set(), 3):
                        self._tasks.setdefault('scrapeDirectory',set()).add(fpath)
        return True
        
    def scrapeMovies(self, path, movies=[], manual=False):
        if not path or not xbmcvfs.exists(path):
            self.log('scrapeMovies, path not accessible: %s' % path, xbmc.LOGWARNING)
            return False
        files = (self.getDirectory(path) or [])
        if len(files) > 0: 
            self.log('scrapeMovies path = %s, files = %s'%(path,len(files)))
            movie_files = {self._pathKey(m['file']) for m in movies if m.get('file')}
            movie_dirs  = {self._pathKey(self._directoryPath(m['file'])) for m in movies if m.get('file')}
            random.shuffle(files)
            root_queued = False
            for file in files:
                if not self._yieldForUI(manual): return False
                fpath = file.get('file')
                if not fpath: continue
                if file.get('filetype') == 'directory':
                    if (file.get('label') or '').lower() in ('.actors', 'extrafanart', 'extrathumbs'): continue
                    pkey = self._pathKey(fpath)
                    if pkey not in movie_dirs or self._unknownMedia(fpath, set(), movie_files, 2):
                        self._tasks.setdefault('scrapeDirectory',set()).add(fpath)
                elif isVideoFile(fpath) and self._pathKey(fpath) not in movie_files and not root_queued:
                    # Loose video file directly in movie root -> scan the parent directory, not the file path
                    self._tasks.setdefault('scrapeDirectory',set()).add(path)
                    root_queued = True
        return True

    def cleanTV(self, tvshowid, show_dialog=None, feedback=False):
        pDialog     = None
        processed   = set()
        attempts = removed = 0
        def rm(eid, fpath, ctx):
            nonlocal attempts, removed
            attempts += 1
            if self._removeEpisode(eid, fpath, ctx): removed += 1
        episodes    = (self.getEpisodes(tvshowid) or [])
        message     = '[DRY RUN] Processing:' if REAL_SETTINGS.getSettingBool('Dry_Run_Enabled') else 'Processing:'
        if episodes and self._excluded(episodes[0].get('showtitle')):
            self.log('cleanTV, excluded show: %s' % episodes[0].get('showtitle'))
            return True
        if episodes and episodes[0] and not self._verifySource(episodes[0].get('file')): return False
        episodes   = [self._episodeKey(episode) for episode in episodes]
        
        if show_dialog is None: show_dialog = REAL_SETTINGS.getSettingBool('Scraper_Show_Dialog')
        duplicates = findDupes(episodes, key='episode_key')
        if feedback or (show_dialog and duplicates):  # context runs always show progress; scheduled only when dupes found
            pDialog = xbmcgui.DialogProgressBG()
            pDialog.create(ADDON_NAME, 'Cleaning TV library entries...')

        try:
            for eidx, episode in enumerate(episodes):
                percent = int((eidx / len(episodes)) * 100) if len(episodes) > 0 else 0
                if self.monitor.waitForAbort(0.05): return False
                elif not self._pauseWhilePlaying(): return False
                elif not episode: continue
                elif not xbmcvfs.exists(episode.get('file', '')):
                    self.log('cleanTV, episode file no longer exists: %s' % episode.get('file'))
                    if pDialog: pDialog.update(percent, message="%s %s\nAbandoned: %s" % (message,episode.get('showtitle',tvshowid),episode.get('label', '')))
                    rm(episode.get('episodeid'), episode.get('file'), "cleanTV (Missing File)")
                else:
                    if episode.get('episode_key') in processed: continue
                    shadow_copies = sorted(duplicates.get(episode.get('episode_key'),{}), key=lambda x: self.get_stream_weight(x.get('file', '')), reverse=True)
                    if shadow_copies:
                        processed.add(episode.get('episode_key'))
                        self.log("cleanTV, episode = %s, shadow_copies = %s" % (episode.get('label'), len(shadow_copies)))
                        master_copy = shadow_copies.pop(0) #duplicate we want to keep weighted by quality keywords.
                        for sidx, shadow_copy in enumerate(shadow_copies):
                            if not shadow_copy: continue
                            elif self.monitor.waitForAbort(0.05): return False
                            if pDialog: pDialog.update(int((sidx / len(shadow_copies)) * 100) if len(shadow_copies) > 0 else 0, message="%s %s\nDuplicates: %s" % (message,episode.get('showtitle',tvshowid),shadow_copy.get('label', '')))

                            if not xbmcvfs.exists(shadow_copy.get('file')):
                                self.log('cleanTV, shadow entry file no longer exists: %s' % shadow_copy.get('file'))
                                rm(shadow_copy.get('episodeid'), shadow_copy.get('file'), "cleanTV (Missing File)")

                            elif master_copy.get('file','-1') == shadow_copy.get('file','0'):
                                if master_copy.get('episode') != shadow_copy.get('episode'):
                                    self.log('cleanTV, skipping multi-episode stack tracking link: %s' % shadow_copy.get('file'))
                                    continue
                                elif master_copy.get('episodeid',-1) != shadow_copy.get('episodeid'):
                                    self.log('cleanTV, duplicate shadow entry detected: %s' % shadow_copy.get('file'))
                                    rm(shadow_copy.get('episodeid'), shadow_copy.get('file'), "cleanTV (Shadow Duplicate)")

                            elif master_copy.get('file','-1') != shadow_copy.get('file','0'):
                                self.log('cleanTV, duplicate entry detected: %s' % shadow_copy.get('file'))
                                rm(shadow_copy.get('episodeid'), shadow_copy.get('file'), "cleanTV (Physical Duplicate)")
        finally:
            if pDialog: pDialog.close()
        if feedback: self._cleanFeedback(attempts, removed)
        return True

    def cleanMovies(self, movies, show_dialog=None, feedback=False):
        pDialog = None
        attempts = removed = 0
        def rm(mid, fpath, ctx):
            nonlocal attempts, removed
            attempts += 1
            if self._removeMovie(mid, fpath, ctx): removed += 1
        movies = [movie for movie in (movies or []) if movie]
        if not movies: return True
        if self._excluded(movies[0].get('label')):
            self.log('cleanMovies, excluded movie: %s' % movies[0].get('label'))
            return True
        if movies and not self._verifySource(movies[0].get('file')): return False
        if show_dialog is None: show_dialog = REAL_SETTINGS.getSettingBool('Scraper_Show_Dialog')
        if show_dialog:
            pDialog = xbmcgui.DialogProgressBG()
            pDialog.create(ADDON_NAME, 'Cleaning Movie library entries...')
        
        message = '[DRY RUN] Processing:' if REAL_SETTINGS.getSettingBool('Dry_Run_Enabled') else 'Processing:'
        shadow_copies = sorted(list(movies), key=lambda x: self.get_stream_weight(x.get('file', '')), reverse=True)
        master_copy   = None
        try:
            while not self.monitor.abortRequested():
                if not shadow_copies: break
                master_copy = shadow_copies.pop(0)
                if xbmcvfs.exists(master_copy.get('file')): break
                else: 
                    self.log('cleanMovies, movie file no longer exists: %s' % master_copy.get('file'))
                    rm(master_copy.get('movieid'), master_copy.get('file'), "cleanMovies (Missing File)")
            if master_copy:
                self.log("cleanMovies, duplicate movies detected (%s) - %s" % (len(movies), master_copy.get('label')))
                for midx, movie in enumerate(shadow_copies):
                    percent = int((midx / len(shadow_copies)) * 100) if len(shadow_copies) > 0 else 0
                    if self.monitor.waitForAbort(0.05): return False
                    elif not self._pauseWhilePlaying(): return False
                    elif not movie: continue
                    elif not xbmcvfs.exists(movie.get('file')):
                        self.log('cleanMovies, movie file no longer exists: %s' % movie.get('file'))
                        if pDialog: pDialog.update(percent, message="%s\nAbandoned: %s" % (message,movie.get('label','')))
                        rm(movie.get('movieid'), movie.get('file'), "cleanMovies (Missing File)")
                    else:
                        if pDialog: pDialog.update(percent, message="Processing: %s" % movie.get('label', ''))
                        if master_copy.get('movieid',-1) != movie.get('movieid'):
                            if master_copy.get('file','-1') == movie.get('file','0'):
                                self.log('cleanMovies, duplicate shadow entry detected: %s' % master_copy.get('file'))
                                rm(movie.get('movieid'), movie.get('file'), "cleanMovies (Shadow copy)")
                            else:
                                self.log('cleanMovies, physical duplicate detected: %s' % movie.get('file'))
                                rm(movie.get('movieid'), movie.get('file'), "cleanMovies (Physical Duplicate)")
        finally:
            if pDialog: pDialog.close()
        if feedback: self._cleanFeedback(attempts, removed)
        return True
       
    def refreshTV(self, shows=[]):
        clean           = REAL_SETTINGS.getSettingBool('Refresh_Clean')
        ignoreNFO       = REAL_SETTINGS.getSettingBool('Refresh_Ignore_NFO')
        includeEpisodes = REAL_SETTINGS.getSettingBool('Refresh_Include_Episodes')
        artOnly         = REAL_SETTINGS.getSettingBool('Refresh_Art_Only')
        self.log('refreshTV shows = %s, clean = %s, ignoreNFO = %s, includeEpisodes = %s, artOnly = %s'%(len(shows),clean,ignoreNFO,includeEpisodes,artOnly))
        if len(shows) > 0: random.shuffle(shows)
        for show in shows:
            if   self.monitor.abortRequested(): return False
            elif artOnly and not self._needsRefresh(show): continue
            tid = show.get('tvshowid')
            if tid is None or int(tid) < 0: continue
            if clean: self._tasks.setdefault('cleanTV',set()).add(tid)
            self._tasks.setdefault('refreshTVshow',set()).add((tid,ignoreNFO,includeEpisodes))
        return True

    def refreshMovies(self, movies=[], clean=None, ignoreNFO=None):
        if clean is None: clean = REAL_SETTINGS.getSettingBool('Refresh_Clean')
        if ignoreNFO is None: ignoreNFO = REAL_SETTINGS.getSettingBool('Refresh_Ignore_NFO')
        artOnly = REAL_SETTINGS.getSettingBool('Refresh_Art_Only')
        self.log('refreshMovies, movies = %s, clean = %s, ignoreNFO = %s, artOnly = %s'%(len(movies),clean,ignoreNFO,artOnly))
        if len(movies) > 0: random.shuffle(movies)
        if clean:
            for group in self._movieDuplicateGroups(movies):
                self._tasks.setdefault('cleanMovies',list()).append(group)
        for movie in movies:
            if self.monitor.abortRequested(): return False
            elif artOnly and not self._needsRefresh(movie): continue
            mid = movie.get('movieid')
            if mid is None or int(mid) < 0: continue
            self._tasks.setdefault('refreshMovie',set()).add((mid,ignoreNFO))
        return True

    def _needsRefresh(self, item):
        art = item.get('art') or {}
        if not (art.get('poster') and art.get('fanart')): return True
        if REAL_SETTINGS.getSettingBool('Refresh_QA_Blank'):
            if not (item.get('plot') or '').strip(): return True
            if not (item.get('mpaa') or '').strip(): return True
        return False

    def _excluded(self, name):
        if not name: return False
        exclude = (REAL_SETTINGS.getSetting('Clean_Exclude') or '').strip()
        if not exclude: return False
        return any(x.strip().lower() == name.strip().lower() for x in exclude.split(',') if x.strip())


    def _verifySource(self, path):
        if not path: return True
        root_share = None
        for proto in ['smb://', 'nfs://', 'ftp://', 'dav://', 'sftp://']:
            if path.lower().startswith(proto):
                parts = path.split('/')
                if   len(parts) >= 4: root_share = f"{parts[0]}//{parts[2]}/{parts[3]}/"
                elif len(parts) >= 3: root_share = f"{parts[0]}//{parts[2]}/"
                if root_share:
                    now = time.time()
                    cached = self._sourceCache.get(root_share)
                    if cached and now - cached[0] < 60:
                        up = cached[1]
                    else:
                        up = xbmcvfs.exists(root_share)
                        self._sourceCache[root_share] = (now, up)
                    if not up:
                        self.log("_verifySource, Network mount root %s is offline! Aborting removal." % root_share, xbmc.LOGERROR)
                        return False
                break
        return True

    def refreshTVshow(self, tvshowid, ignorenfo=True, includeEpisodes=True):
        if tvshowid is None or int(tvshowid) < 0: return False
        self.log('refreshTVshow, tvshowid = %s, ignorenfo = %s, includeEpisodes = %s' % (tvshowid, ignorenfo, includeEpisodes))
        return refreshTVshow(tvshowid, ignorenfo, includeEpisodes)

    def refreshMovie(self, movieid, ignorenfo=True):
        if movieid is None or int(movieid) < 0: return False
        self.log('refreshMovie, movieid = %s, ignorenfo = %s' % (movieid, ignorenfo))
        return refreshMovie(movieid, ignorenfo)

    def _episodeKey(self, episode):
        episode = dict(episode or {})
        episode['episode_key'] = (
            episode.get('tvshowid'),
            episode.get('season'),
            episode.get('episode')
        )
        return episode

    def _movieKey(self, movie):
        imdb = (movie.get('imdbnumber') or '').strip()
        if imdb: return ('imdb', imdb)
        return ('label', movie.get('label'), movie.get('year'))

    def _movieDuplicateGroups(self, movies):
        groups = {}
        for movie in movies or []:
            if not movie: continue
            groups.setdefault(self._movieKey(movie), []).append(movie)
        return [group for group in groups.values() if len(group) > 1]

    def _directoryPath(self, path):
        path = path or ''
        if '://' in path:
            idx = path.rstrip('/').rfind('/')
            return path[:idx + 1] if idx > -1 else path
        directory = os.path.dirname(path)
        if directory and not directory.endswith((os.sep, '/', '\\')):
            directory += os.sep
        return directory

    def _pathKey(self, path):
        return (path or '').replace('\\', '/').rstrip('/').lower()

    def _unknownMedia(self, dirpath, known_tv, known_movies, depth):
        # walk up to depth levels below dirpath looking for media files the library lacks
        if depth <= 0: return False
        skip_dirs = ('.actors', 'extrafanart', 'extrathumbs', 'extras', 'featurettes', 'trailers', 'sample', 'behind the scenes', 'deleted scenes')
        for e in (self.getDirectory(dirpath) or []):
            f = self._pathKey(e.get('file'))
            lbl = (e.get('label') or '').lower()
            if e.get('filetype') == 'file':
                if isVideoFile(f) and 'sample' not in lbl and f not in known_tv and f not in known_movies:
                    return True
            elif lbl not in skip_dirs:
                if self._unknownMedia(e.get('file'), known_tv, known_movies, depth - 1):
                    return True
        return False

    def _needsScan(self, path):
        # Peer scan verify (scan-push flow): False = this library already has everything
        # under path, so the redundant scan can be skipped. Anything uncertain -> True,
        # because a Kodi scan is the cheapest authority. Handles fresh items (new folder),
        # new episodes of a known show (episode-file walk) and movie folders; roots or
        # multi-show paths fall through to an unconditional scan.
        try:
            npath = self._pathKey(path)
            if not npath: return True
            # module-level getMovies/getTVshows: fresh, a stale @cacheit list could miss
            # newly added items on a shared MySQL DB or trigger redundant scans
            movies = {self._pathKey(m.get('file')) for m in (getMovies() or [])}
            if npath in movies: return False           # path is a known movie file
            rel = []
            for s in (getTVshows() or []):
                sf = self._pathKey(s.get('file'))
                if sf and (sf == npath or npath.startswith(sf + '/')):
                    rel.append((sf, s))
            if len(rel) > 1: return True               # root / multi-show: too broad to verify
            if len(rel) == 1:
                sf, show = rel[0]
                # module-level getEpisodes: fresh, a stale cache could skip a needed scan
                known_tv = {sf} | {self._pathKey(e.get('file')) for e in (getEpisodes(show.get('tvshowid')) or [])}
                if npath == sf:
                    return self._unknownMedia(path, known_tv, movies, 2)   # show folder -> seasons -> files
                if npath.startswith(sf + '/'):
                    return self._unknownMedia(path, known_tv, movies, 1)   # season/sub folder -> files
                return True                             # path sits above the show: too broad
            files = [k for k in (self.getDirectory(path) or []) if k.get('filetype') == 'file']
            if files:
                return any(self._pathKey(k.get('file')) not in movies for k in files)
            return True                                 # fresh/unknown structure - scan
        except Exception as e:
            self.log('_needsScan failed (%s) - scanning to be safe' % e, xbmc.LOGWARNING)
            return True

    def get_stream_weight(self, file_path):
        weight = 0
        normalized = (file_path or '').lower()
        if   "2160p" in normalized or "4k" in normalized: weight += 50
        elif "1080p" in normalized: weight += 30
        elif "720p"  in normalized: weight += 10
        if   "remux" in normalized: weight += 20
        if   "x265"  in normalized or "hevc" in normalized: weight += 15
        if   "x264"  in normalized or "h264" in normalized: weight += 5
        if not normalized.startswith(('smb:', 'nfs:')): weight += 5
        return weight

    def runRefresh(self, manual=False):
        # manual=True (menu) shows a busy dialog; scheduled runs stay silent in the background
        pDialog = xbmcgui.DialogProgressBG()
        if manual: pDialog.create(ADDON_NAME, 'Refreshing library...')
        try:
            result = (self.refreshTV((self.getTVshows()    or [])) & 
                    self.refreshMovies((self.getMovies() or [])))
            if result: notification(LANGUAGE(32024))
            return result
        except Exception as e:
            self.log('runRefresh, Scan failed! %s'%(e), xbmc.LOGERROR)
            notification(LANGUAGE(32009))
            return False
        finally:
            if manual: pDialog.close()

    def runClean(self, manual=False):
        # manual=True (menu) shows a busy dialog; post-scan/scheduled runs stay silent
        pDialog = xbmcgui.DialogProgressBG()
        if manual: pDialog.create(ADDON_NAME, 'Cleaning library...')
        try:
            self._alertOfflineShares()
            tvshows  = self.getTVshows() or []
            movies   = self.getMovies() or []
            tv_ok    = True
            movie_ok = True
            for idx, show in enumerate(tvshows):
                if self.monitor.waitForAbort(0.05): return False
                elif not self._pauseWhilePlaying(): return False
                if manual: pDialog.update(int((idx / len(tvshows)) * 100) if tvshows else 0, message='Cleaning TV shows...')
                tv_ok = self.cleanTV(show.get('tvshowid'), False) and tv_ok  # False: runClean owns the dialog
            remaining_movies = []
            for movie in movies:
                if self.monitor.waitForAbort(0.05): return False
                elif not self._pauseWhilePlaying(): return False
                elif self._excluded(movie.get('label')):
                    remaining_movies.append(movie)
                    continue
                if movie.get('file') and not xbmcvfs.exists(movie.get('file')):
                    self.log('cleanMovies, movie file no longer exists: %s' % movie.get('file'))
                    if not self._removeMovie(movie.get('movieid'), movie.get('file'), "cleanMovies (Missing File)"):
                        remaining_movies.append(movie)
                else:
                    remaining_movies.append(movie)
            if manual: pDialog.update(message='Cleaning movies...')
            for group in self._movieDuplicateGroups(remaining_movies):
                if self.monitor.waitForAbort(0.05): return False
                elif not self._pauseWhilePlaying(): return False
                movie_ok = self.cleanMovies(group, False) and movie_ok  # False: runClean owns the dialog
            result = tv_ok and movie_ok
            if result: notification(LANGUAGE(32024))
            return result
        except Exception as e:
            self.log('runClean, Scan failed! %s'%(e), xbmc.LOGERROR)
            notification(LANGUAGE(32009))
            return False
        finally:
            if manual: pDialog.close()

    def cleanSeason(self, tvshowid, season):
        # confirmation happens in the context script; this runs the confirmed, gated pass
        try:
            eps = [e for e in (getEpisodes(tvshowid) or []) if e.get('season') == season]  # module-level: cached self.getEpisodes goes stale after removals
            if not eps:
                self.log('cleanSeason, no episodes for showid=%s season=%s' % (tvshowid, season))
                return True
            showtitle = eps[0].get('showtitle', '')
            if self._excluded(showtitle): return False
            pDialog = xbmcgui.DialogProgressBG()
            pDialog.create(ADDON_NAME, 'Processing season...')
            removed = 0
            try:
                for eidx, e in enumerate(eps):
                    if self.monitor.waitForAbort(0.01): return False
                    elif not self._pauseWhilePlaying(): return False
                    pDialog.update(int((eidx / len(eps)) * 100), message='%s - Season %d: %s' % (showtitle, season, e.get('label', '')))
                    if self._removeEpisode(e.get('episodeid'), e.get('file'), 'cleanSeason'): removed += 1
            finally:
                pDialog.close()
            if REAL_SETTINGS.getSettingBool('Dry_Run_Enabled'): notification(LANGUAGE(32063))
            else: notification(LANGUAGE(32064) % (removed, len(eps)))
            self._keptFilesNote(removed)
            return True
        except Exception as e:
            self.log('cleanSeason failed! %s' % e, xbmc.LOGERROR)
            return False

    def markWatched(self, tvshowid, season, watched):
        try:
            eps = sendJSON({"method":"VideoLibrary.GetEpisodes",
                            "params":{"tvshowid":tvshowid,"properties":["season","episode","playcount","file"]}}).get('result',{}).get('episodes', [])
            if season is not None: eps = [e for e in eps if e.get('season') == season]
            if not eps:
                self.log('markWatched, no episodes for showid=%s season=%s' % (tvshowid, season))
                return True
            now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')  # Kodi date format, not isoformat 'T'
            pDialog = xbmcgui.DialogProgressBG()
            pDialog.create(ADDON_NAME, 'Marking watched...')
            updated = 0
            sync_items = {}
            try:
                for eidx, e in enumerate(eps):
                    if self.monitor.waitForAbort(0.02): return False
                    self._suppressWatchPush = time.time() + 5
                    pDialog.update(int((eidx / len(eps)) * 100))
                    params = {'episodeid': e.get('episodeid')}
                    if watched:
                        new_pc = (e.get('playcount') or 0) + 1
                        params.update({'playcount': new_pc, 'lastplayed': now})
                        st = {'playcount': new_pc, 'lastplayed': now, 'resume': None}
                    else:
                        params.update({'playcount': 0, 'lastplayed': None, 'resume': None})
                        st = {'playcount': 0, 'lastplayed': None, 'resume': None}
                    if sendJSON({"method":"VideoLibrary.SetEpisodeDetails","params":params}).get('result') == 'OK':
                        updated += 1
                        if e.get('file'):
                            sync_items[e['file']] = st
            finally:
                self._suppressWatchPush = time.time() + 3
                pDialog.close()
            if sync_items and hasattr(self, 'sync'):
                self.sync.queue_msg('WatchedUpdate', {'items': sync_items})
            notification(LANGUAGE(32069) % updated)
            return True
        except Exception as e:
            self.log('markWatched failed! %s' % e, xbmc.LOGERROR)
            return False

    def removeMovieEntry(self, movieid):
        # prompt already shown by the context script; this runs the confirmed, gated removal
        try:
            d = sendJSON({"method":"VideoLibrary.GetMovieDetails",
                          "params":{"movieid":movieid,"properties":["label","file"]}}).get('result',{}).get('movie')
            if not d:
                notification(LANGUAGE(32085))
                return False
            if self._excluded(d.get('label')):
                self.log('removeMovieEntry, excluded: %s' % d.get('label'))
                return False
            removed = 1 if self._removeMovie(movieid, d.get('file',''), 'removeMovieEntry') else 0
            self._cleanFeedback(1, removed)
            self._keptFilesNote(removed)
            return True
        except Exception as e:
            self.log('removeMovieEntry failed! %s' % e, xbmc.LOGERROR)
            return False

    def removeEpisodeEntry(self, episodeid):
        # prompt already shown by the context script; same gates as every other library/file removal
        try:
            d = sendJSON({"method":"VideoLibrary.GetEpisodeDetails",
                          "params":{"episodeid":episodeid,"properties":["file","showtitle"]}}).get('result',{}).get('episode')
            if not d:
                notification(LANGUAGE(32085))
                return False
            if self._excluded(d.get('showtitle')):
                self.log('removeEpisodeEntry, excluded show: %s' % d.get('showtitle'))
                return False
            removed = 1 if self._removeEpisode(episodeid, d.get('file',''), 'removeEpisodeEntry') else 0
            self._cleanFeedback(1, removed)
            self._keptFilesNote(removed)
            return True
        except Exception as e:
            self.log('removeEpisodeEntry failed! %s' % e, xbmc.LOGERROR)
            return False

    def removeShowEntry(self, tvshowid):
        # prompt already shown by the context script; show row only drops when every episode
        # entry actually went - never bypasses an offline-share abort
        try:
            d = sendJSON({"method":"VideoLibrary.GetTVShowDetails",
                          "params":{"tvshowid":tvshowid,"properties":["title"]}}).get('result',{}).get('tvshow')
            title = (d or {}).get('title', '')
            if self._excluded(title):
                self.log('removeShowEntry, excluded: %s' % title)
                return False
            if REAL_SETTINGS.getSettingBool('Dry_Run_Enabled'):
                notification(LANGUAGE(32063))
                return True
            eps = getEpisodes(tvshowid) or []  # module-level: fresh, not the cached wrapper
            attempts = removed = 0
            def rm(e):
                nonlocal attempts, removed
                attempts += 1
                if self._removeEpisode(e.get('episodeid'), e.get('file'), 'removeShowEntry'): removed += 1
            pDialog = xbmcgui.DialogProgressBG()
            pDialog.create(ADDON_NAME, 'Removing show...')
            try:
                for eidx, e in enumerate(eps):
                    if self.monitor.waitForAbort(0.01): return False
                    elif not self._pauseWhilePlaying(): return False
                    pDialog.update(int((eidx / len(eps)) * 100))
                    rm(e)
            finally:
                pDialog.close()
            if removed == attempts:  # everything actually went - safe to drop the show row too
                resp = sendJSON({"method":"VideoLibrary.RemoveTVShow","params":{"tvshowid":tvshowid}})
                self.log('removeShowEntry, RemoveTVShow response: %s' % resp)
                if resp.get('result') == 'OK':
                    attempts += 1
                    removed += 1
                else:
                    # never report success for a show row that stayed behind
                    notification('%s: episodes removed, but the show entry remains (a library clean will drop it)' % title)
            elif attempts:
                notification('%s: some episodes could not be removed - show entry kept' % title)
            self._cleanFeedback(attempts, removed)
            self._keptFilesNote(removed)
            return True
        except Exception as e:
            self.log('removeShowEntry failed! %s' % e, xbmc.LOGERROR)
            return False

    def _shareRoot(self, path):
        if not path or not path.startswith(('smb:','nfs:','ftp:','dav:','sftp:')): return None
        parts = path.split('/')
        return (f"{parts[0]}//{parts[2]}/{parts[3]}/" if len(parts) >= 4 else f"{parts[0]}//{parts[2]}/") if len(parts) >= 3 else None

    def _alertOfflineShares(self):
        if not REAL_SETTINGS.getSettingBool('Alert_Offline_Shares'): return
        for path in self._sourcePaths('Scraper_TV_Folder') + self._sourcePaths('Scraper_Movie_Folder'):
            root_share = self._shareRoot(path)
            if root_share and not xbmcvfs.exists(root_share) and root_share not in self._warned:
                self._warned.add(root_share)
                self.log('_alertOfflineShares, share offline: %s' % root_share, xbmc.LOGWARNING)
                notification('%s: %s' % (ADDON_NAME, root_share), header=LANGUAGE(32037), icon=xbmcgui.NOTIFICATION_WARNING, show=True)

    def _watchShares(self):
        # offline->online transition detection on configured remote sources -> auto-rescan
        if not REAL_SETTINGS.getSettingBool('Share_Watch_Enabled'): return
        now = time.time()
        if now - self._lastShareCheck < 60: return
        self._lastShareCheck = now
        for path in self._sourcePaths('Scraper_TV_Folder') + self._sourcePaths('Scraper_Movie_Folder'):
            root = self._shareRoot(path)
            if not root: continue
            up = xbmcvfs.exists(root)
            prev = self._shareState.get(root)
            self._shareState[root] = up
            if prev is False and up:
                self.log('_watchShares, share recovered: %s -> rescanning %s' % (root, path))
                notification(LANGUAGE(32078))
                self._que(self.scrapeDirectory, 2, path)

    def runBackup(self, manual=False):
        # manual=True (menu) shows a busy dialog; scheduled runs stay silent
        folder = REAL_SETTINGS.getSetting('Backup_Folder')
        if not folder or not xbmcvfs.exists(folder):
            self.log('runBackup, invalid folder: %s' % folder, xbmc.LOGWARNING)
            if manual:
                notification('Backup folder is not configured or unreachable', icon=xbmcgui.NOTIFICATION_WARNING)
            return False
        pDialog = xbmcgui.DialogProgressBG()
        if manual: pDialog.create(ADDON_NAME, 'Exporting library backup...')
        try:
            sub = '%s/powertoys-%s' % (folder.rstrip('/\\'), time.strftime('%Y%m%d-%H%M'))
            xbmcvfs.mkdirs(sub)
            self.log('runBackup, exporting library to %s' % sub)
            resp = sendJSON({"method":"VideoLibrary.Export","params":{"path":sub,"playlists":False,"movies":{"enabled":True,"thumbnails":False},"tvshows":{"enabled":True,"episodes":True,"thumbnails":False}}})
            ok = resp.get('result') == 'OK'
            if ok:
                pruned = self._pruneBackups(folder)
                if REAL_SETTINGS.getSettingBool('Dry_Run_Enabled'):
                    if pruned: notification(LANGUAGE(32063))  # dry run never deletes
                else:
                    notification(LANGUAGE(32036), show=True)
            return ok
        finally:
            if manual: pDialog.close()

    def _pruneBackups(self, folder):
        # ponytail: automatic prune after a successful export; consent = Backup_Keep_Count setting,
        # deletions still gated by Dry Run. No prompt possible on an unattended scheduled run.
        keep = REAL_SETTINGS.getSettingInt('Backup_Keep_Count')
        if keep <= 0: return 0
        try:
            dirs, _files = xbmcvfs.listdir(folder)
            ours = sorted([d for d in (dirs or []) if d.startswith('powertoys-')], reverse=True)  # timestamp names = chronological
            pruned = 0
            for d in ours[keep:]:
                target = '%s/%s' % (folder.rstrip('/\\'), d)
                if REAL_SETTINGS.getSettingBool('Dry_Run_Enabled'):
                    self.log('_pruneBackups [DRY RUN] would remove: %s' % target)
                    pruned += 1
                    continue
                if xbmcvfs.rmdir(target, True):
                    self.log('_pruneBackups removed: %s' % target)
                    pruned += 1
            return pruned
        except Exception as e:
            self.log('_pruneBackups failed: %s' % e, xbmc.LOGWARNING)
            return 0

    def runCacheClean(self):
        # interactive system cache cleanup: always prompt, Dry Run gates the deletes
        try:
            tempdir  = xbmcvfs.translatePath('special://temp/')
            packdir  = xbmcvfs.translatePath('special://packages/')
            logdir   = xbmcvfs.translatePath('special://logpath/')
            def dirsize(path):
                total = 0
                try:
                    _dirs, files = xbmcvfs.listdir(path)
                    for f in (files or []):
                        try: total += xbmcvfs.Stat(path + f).st_size()
                        except Exception: pass
                    for d in (_dirs or []):
                        total += dirsize(path + d + '/')
                except Exception: pass
                return total
            old_logs = []
            logsize = 0
            pDialog = xbmcgui.DialogProgressBG()
            pDialog.create(ADDON_NAME, 'Calculating cache sizes...')
            try:
                try:
                    _dirs, files = xbmcvfs.listdir(logdir)
                    for f in (files or []):
                        if f == 'kodi.log': continue  # active log stays
                        try:
                            logsize += xbmcvfs.Stat(logdir + f).st_size()
                            old_logs.append(logdir + f)
                        except Exception: pass
                except Exception: pass
                t_size, p_size = dirsize(tempdir), dirsize(packdir)
            finally:
                pDialog.close()
            body = 'temp: %s\npackages: %s\nold logs: %s\n\nDelete these files?' % (format_size(t_size), format_size(p_size), format_size(logsize))
            if REAL_SETTINGS.getSettingBool('Dry_Run_Enabled'): body = '[DRY RUN]\n%s' % body
            if not xbmcgui.Dialog().yesno(LANGUAGE(32070), body): return False
            if REAL_SETTINGS.getSettingBool('Dry_Run_Enabled'):
                notification(LANGUAGE(32063))
                return True
            freed, removed = 0, 0
            def wipe(path):
                nonlocal freed, removed
                try:
                    _dirs, files = xbmcvfs.listdir(path)
                    for f in (files or []):
                        try:
                            sz = xbmcvfs.Stat(path + f).st_size()
                            if xbmcvfs.delete(path + f): freed += sz; removed += 1
                        except Exception: pass
                    for d in (_dirs or []): wipe(path + d + '/')
                except Exception: pass
            pDialog = xbmcgui.DialogProgressBG()
            pDialog.create(ADDON_NAME, 'Deleting cache files...')
            try:
                wipe(tempdir)
                wipe(packdir)
                for f in old_logs:
                    try:
                        if xbmcvfs.delete(f): removed += 1
                    except Exception: pass
            finally:
                pDialog.close()
            notification('%s: %s (%d)' % (LANGUAGE(32071), format_size(freed), removed))
            return True
        except Exception as e:
            self.log('runCacheClean failed: %s' % e, xbmc.LOGERROR)
            return False

    def runRamFree(self):
        # cross-platform RAM free: Python gc plus a best-effort platform allocator trim
        if self._isPlaying():
            self.log('runRamFree: skipped while playing')
            return False
        try:
            def freeMB():
                try: return int(xbmc.getInfoLabel('System.Memory(free)') or 0) // 1048576
                except Exception: return -1
            before = freeMB()
            collected = gc.collect()
            trimmed = self._trimAllocator()
            after = freeMB()
            self.log('runRamFree: gc=%d objects, trim=%s, free %dMB -> %dMB' % (collected, trimmed, before, after))
            notification(LANGUAGE(32082) % (max(before - after, 0) if before >= 0 and after >= 0 else 0, collected, after))
            return True
        except Exception as e:
            self.log('runRamFree failed: %s' % e, xbmc.LOGERROR)
            return False

    def _trimAllocator(self):
        # best-effort per-platform memory trim of Kodi's own process; unsupported platforms no-op.
        # cannot purge other apps - Kodi's sandbox has no API for that.
        try:
            if sys.platform.startswith('linux'):
                try:
                    ctypes.CDLL('libc.so.6').malloc_trim(0)  # glibc: return freed heap pages to OS
                    return 'malloc_trim'
                except Exception:
                    try:
                        ctypes.CDLL(None).mallopt(-100, 0)  # Android bionic M_PURGE; unknown tags no-op
                        return 'mallopt'
                    except Exception:
                        return None
            elif sys.platform == 'win32':
                k32 = ctypes.windll.kernel32
                k32.GetCurrentProcess.restype = ctypes.c_void_p
                k32.SetProcessWorkingSetSize.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t]
                # (SIZE_T)-1 trims own working set to minimum; brief page-in churn possible afterwards
                k32.SetProcessWorkingSetSize(k32.GetCurrentProcess(), ctypes.c_size_t(-1), ctypes.c_size_t(-1))
                return 'workingset'
        except Exception as e:
            self.log('_trimAllocator: %s' % e, xbmc.LOGDEBUG)
        return None

    def runTexture(self, manual=False):
        # manual=True (menu) shows a busy dialog; scheduled runs stay silent
        pDialog = xbmcgui.DialogProgressBG()
        if manual: pDialog.create(ADDON_NAME, 'Running texture maintenance...')
        try:
            dry = REAL_SETTINGS.getSettingBool('Dry_Run_Enabled')
            self.log('runTexture, dry_run = %s' % dry)
            stale, orphans = texture_maintenance(dry_run=dry, pause_cb=self._pauseWhilePlaying)
            self.log('runTexture, stale removed = %s, orphans removed = %s' % (stale, orphans))
            return True
        except Exception as e:
            self.log('runTexture failed: %s' % e, xbmc.LOGERROR)
            return False
        finally:
            if manual: pDialog.close()

    def runMusic(self, manual=False):
        # manual=True (menu) shows a busy dialog; scheduled runs stay silent
        try:
            self.log('runMusic, scanning music library')
            pDialog = xbmcgui.DialogProgressBG()
            if manual: pDialog.create(ADDON_NAME, 'Scanning music library...')
            try:
                sendJSON({"method":"AudioLibrary.Scan"})
                if self.monitor.waitForAbort(2.0): return False  # let the scan actually start
                while not self.monitor.abortRequested() and xbmc.getCondVisibility('Library.IsScanningMusic'):
                    if self.monitor.waitForAbort(1.0): return False
                if REAL_SETTINGS.getSettingBool('Music_Clean'):
                    if not self._pauseWhilePlaying(): return False
                    self.log('runMusic, cleaning music library')
                    if manual: pDialog.update(message='Cleaning music library...')
                    sendJSON({"method":"AudioLibrary.Clean"})
                    if self.monitor.waitForAbort(2.0): return False
                    while not self.monitor.abortRequested() and xbmc.getCondVisibility('Library.IsScanningMusic'):
                        if self.monitor.waitForAbort(1.0): return False
            finally:
                if manual: pDialog.close()
            notification(LANGUAGE(32024))
            return True
        except Exception as e:
            self.log('runMusic failed: %s' % e, xbmc.LOGERROR)
            return False

    def healthReport(self):
        try:
            pDialog = xbmcgui.DialogProgressBG()
            pDialog.create(ADDON_NAME, 'Building health report...')
            try:
                report = self._cachedReport()
            finally:
                pDialog.close()
            self.log('healthReport:\n%s' % report)
            xbmcgui.Dialog().textviewer(LANGUAGE(32035), report)
            return True
        except Exception as e:
            self.log('healthReport failed: %s' % e, xbmc.LOGERROR)
            notification('Health report failed: %s' % e, show=True)
            return False

    def _cachedReport(self, ttl_minutes=5):
        # scanning every episode's file can take a while; cache so a re-run within
        # a few minutes answers instantly (also serves the /report endpoint)
        cached = self.cache.get('healthreport', checksum=ADDON_VERSION, json_data=True)
        if cached: return cached
        report = self._buildReport()
        try:
            self.cache.set('healthreport', report, checksum=ADDON_VERSION,
                           expiration=datetime.timedelta(minutes=ttl_minutes), json_data=True)
        except Exception as e:
            self.log('_cachedReport set failed: %s' % e, xbmc.LOGDEBUG)
        return report

    def _buildReport(self):
        # module-level fresh queries - the self.getXXX wrappers are @cacheit'd and can be
        # up to Scraper_Interval_DAYS stale, which made the report show old counts
        tvshows = (getTVshows() or [])
        movies  = (getMovies() or [])
        episodes_total, missing, dupes = 0, [], []
        for show in tvshows:
            eps = (getEpisodes(show.get('tvshowid')) or [])
            episodes_total += len(eps)
            eps = [self._episodeKey(e) for e in eps]
            for e in eps:
                if e.get('file') and not xbmcvfs.exists(e.get('file')): missing.append(e.get('file'))
            for key, group in findDupes(eps, key='episode_key').items():
                g = group[0]
                dupes.append('TV %s S%02dE%02d: %d copies' % (g.get('showtitle') or 'Unknown', g.get('season') or 0, g.get('episode') or 0, len(group)))
        missing_movies = [m.get('file') for m in movies if m.get('file') and not xbmcvfs.exists(m.get('file'))]
        missing.extend(missing_movies)
        for group in self._movieDuplicateGroups(movies):
            dupes.append('Movie %s: %d copies' % (group[0].get('label'), len(group)))
        nxscraper = self.cache.get('runScraper') or 0
        nxrefresh = self.cache.get('runRefresh') or 0
        nxtbackup = self.cache.get('runBackup') or 0
        nxttexture = self.cache.get('runTexture') or 0
        tex_rows, tex_bytes = cache_stats()
        lines = [
            'TV Shows: %d' % len(tvshows),
            'Episodes: %d' % episodes_total,
            'Movies: %d' % len(movies),
            'Texture cache: %d rows, %s' % (tex_rows, format_size(tex_bytes)),
            '',
            'Missing files: %d' % len(missing),
        ]
        lines.extend('  %s' % m for m in missing[:25])
        if len(missing) > 25: lines.append('  ... and %d more' % (len(missing) - 25))
        lines.append('')
        lines.append('Duplicate groups: %d' % len(dupes))
        lines.extend('  %s' % d for d in dupes[:25])
        if len(dupes) > 25: lines.append('  ... and %d more' % (len(dupes) - 25))
        lines.append('')
        lines.append('Next scraper run:  %s' % (time.strftime('%Y-%m-%d %H:%M', time.localtime(nxscraper)) if nxscraper else 'n/a'))
        lines.append('Next refresh run:  %s' % (time.strftime('%Y-%m-%d %H:%M', time.localtime(nxrefresh)) if nxrefresh else 'n/a'))
        lines.append('Next backup run:   %s' % (time.strftime('%Y-%m-%d %H:%M', time.localtime(nxtbackup)) if nxtbackup else 'n/a'))
        lines.append('Next texture run:  %s' % (time.strftime('%Y-%m-%d %H:%M', time.localtime(nxttexture)) if nxttexture else 'n/a'))
        return '\n'.join(lines)

    def _removeEpisode(self, episode_id, file_path, context=""):
        if not self._verifySource(file_path): return False
        if REAL_SETTINGS.getSettingBool('Dry_Run_Enabled'):
            self.log('[DRY RUN] %s -> Skipping removal of Episode ID: %s (%s)' % (context, episode_id, file_path))
            return False
        self.log('%s -> Removing Database Entry for Episode ID: %s' % (context, episode_id))
        ok = removeEpisode(episode_id)
        if ok and file_path and REAL_SETTINGS.getSettingBool('Delete_Enabled') and xbmcvfs.exists(file_path):
            xbmcvfs.delete(file_path)
        return ok

    def _removeMovie(self, movie_id, file_path, context=""):
        if not self._verifySource(file_path): return False
        if REAL_SETTINGS.getSettingBool('Dry_Run_Enabled'):
            self.log('[DRY RUN] %s -> Skipping removal of Movie ID: %s (%s)' % (context, movie_id, file_path))
            return False
        self.log('%s -> Removing Database Entry for Movie ID: %s' % (context, movie_id))
        ok = removeMovie(movie_id)
        if ok and file_path and REAL_SETTINGS.getSettingBool('Delete_Enabled') and xbmcvfs.exists(file_path):
            xbmcvfs.delete(file_path)
        return ok

    def _cleanFeedback(self, attempts, removed):
        # context actions must always answer: what was found, what changed, or that nothing matched
        if attempts <= 0:            notification(LANGUAGE(32085))
        elif REAL_SETTINGS.getSettingBool('Dry_Run_Enabled'): notification(LANGUAGE(32063))
        else:                        notification(LANGUAGE(32064) % (removed, attempts))

    def _keptFilesNote(self, removed):
        # entries went but files stayed - remind that a library removal isn't permanent
        if removed and not REAL_SETTINGS.getSettingBool('Dry_Run_Enabled') and not REAL_SETTINGS.getSettingBool('Delete_Enabled'):
            notification('Removed from library - files kept on disk (a later scan can re-add them)')


if __name__ == '__main__': Service()._start()
