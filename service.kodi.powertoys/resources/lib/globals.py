#   Copyright (C) 2025 Lunatixz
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
import time, traceback, json, os, platform
import datetime, random, sys
import urllib.request

try:    from simplecache             import SimpleCache
except: from simplecache.simplecache import SimpleCache #pycharm stub

from contextlib  import contextmanager
from functools   import wraps
from kodi_six    import xbmc, xbmcaddon, xbmcgui, xbmcvfs

# Plugin Info
ADDON_ID            = 'service.kodi.powertoys'
REAL_SETTINGS       = xbmcaddon.Addon(id=ADDON_ID)
ADDON_NAME          = REAL_SETTINGS.getAddonInfo('name')
ADDON_VERSION       = REAL_SETTINGS.getAddonInfo('version')
ICON                = REAL_SETTINGS.getAddonInfo('icon')
FANART              = REAL_SETTINGS.getAddonInfo('fanart')
LANGUAGE            = REAL_SETTINGS.getLocalizedString

_DEBUG_ENABLED = REAL_SETTINGS.getSettingBool('Enable_Debugging')

def refreshDebugSetting():
    global _DEBUG_ENABLED
    _DEBUG_ENABLED = REAL_SETTINGS.getSettingBool('Enable_Debugging')
    _KODI_WEB_AUTH.clear()

def log(msg, level=xbmc.LOGDEBUG):
    if not _DEBUG_ENABLED and level < xbmc.LOGWARNING: return
    if level == xbmc.LOGERROR: msg = '%s, %s'%(msg,traceback.format_exc())
    xbmc.log('%s-%s-%s'%(ADDON_ID,ADDON_VERSION,str(msg)),level)
    
def dumpJSON(item={}, fle=None, idnt=None, sortkey=False, separators=(',', ':')):
    try:
        if fle and hasattr(item,'write'):    
            json.dump(item, fle, indent=idnt, sort_keys=sortkey, separators=separators)
            return True
        if isinstance(item, (str, bytes)): return item
        return json.dumps(item, indent=idnt, sort_keys=sortkey, separators=separators)
    except Exception as e:
        log('dumpJSON failed! %s'%(e), xbmc.LOGERROR)
        return ''
        
def loadJSON(item=""):
    try:
        if not item: return {}
        if isinstance(item, (dict, list)): return item
        if hasattr(item, 'read'):          return json.load(item)
        if isinstance(item, (str, bytes)): return json.loads(item)
    except json.JSONDecodeError: return {}
    except Exception as e:
        log('loadJSON failed! %s'%(e), xbmc.LOGERROR)
        return {}
        
def cacheit(expiration=datetime.timedelta(hours=1), checksum=ADDON_VERSION, json_data=True):
    def internal(method):
        @wraps(method)
        def wrapper(*args, **kwargs):
            method_class = args[0]
            cacheName = "%s.%s"%(method_class.__class__.__name__, method.__name__)
            for item in args[1:]: cacheName += u".%s"%item
            for k, v in list(kwargs.items()): cacheName += u".%s"%(v)
            results = method_class.cache.get(cacheName.lower(), checksum, json_data)
            if results: return results
            res = method(*args, **kwargs)
            method_class.cache.set(cacheName.lower(), res, checksum, expiration, json_data)
            return res
        return wrapper
    return internal
    
def getInfoLabel(key, default=""):
    return (xbmc.getInfoLabel(key) or default)
    
def isScanning():
    return (xbmc.getCondVisibility('Library.IsScanningVideo') or False)

def isPlaying():
    return (xbmc.getCondVisibility('Player.Playing') or False)

_VIDEO_EXTS = None

def getVideoExtensions():
    global _VIDEO_EXTS
    if _VIDEO_EXTS is None:
        raw = xbmc.getSupportedMedia('video') or ''
        skip = {'.zip', '.rar', '.7z', '.tar', '.gz', '.m3u', '.m3u8', '.pls', '.wpl', '.xspf', '.url', '.cue'}
        _VIDEO_EXTS = tuple(e.strip().lower() for e in raw.split('|') if e.strip().startswith('.') and e.strip().lower() not in skip)
    return _VIDEO_EXTS

def isVideoFile(path):
    exts = getVideoExtensions()
    return bool(path) and (path.lower().endswith(exts) if exts else True)

def findDupes(items=[], key='label'):
    if items is None: items = []
    matches = {}
    for item in items:
        if key in item: 
            matches.setdefault(item[key],[]).append(item)
    return {k: v for k, v in matches.items() if len(v) > 1}
    
def timeString2Seconds(string): #hh:mm:ss
    try:    return int(sum(x*y for x, y in zip(list(map(float, string.split(':')[::-1])), (1, 60, 3600, 86400))))
    except: return -1

def notification(message, header=ADDON_NAME, sound=False, time=4000, icon=ICON, show=True):
    # show=True by default: every bare notification() call actually displays; the old
    # show=None default silently discarded ~28 result/feedback toasts across the addon
    log('notificationDialog: %s, show = %s'%(message,show))
    ## - Builtin Icons:
    ## - xbmcgui.NOTIFICATION_INFO
    ## - xbmcgui.NOTIFICATION_WARNING
    ## - xbmcgui.NOTIFICATION_ERROR
    if show:
        try:    xbmcgui.Dialog().notification(header, message, icon, time, sound=sound)
        except: xbmc.executebuiltin("Notification(%s, %s, %d, %s)" % (header, message, time, icon))
    return True
         
_KODI_WEB_AUTH = {}   # {'header': {...}|None} - Kodi webserver creds, read once per process

def kodiAuthHeader():
    # Basic auth for OUTBOUND calls to a peer's Kodi /jsonrpc endpoint. What secures
    # that endpoint is the Kodi webserver user/pass (same setting on every box), NOT
    # our QR-server auth. UTF-8 encode per RFC 7617.
    if 'header' not in _KODI_WEB_AUTH:
        try:
            import base64
            u = sendJSON({"method":"Settings.GetSettingValue","params":{"setting":"services.webserverusername"}}).get('result',{}).get('value') or ''
            p = sendJSON({"method":"Settings.GetSettingValue","params":{"setting":"services.webserverpassword"}}).get('result',{}).get('value') or ''
            _KODI_WEB_AUTH['header'] = ({'Authorization': 'Basic ' + base64.b64encode(('%s:%s' % (u, p)).encode('utf-8')).decode('ascii')}
                                        if u else None)
        except Exception:
            _KODI_WEB_AUTH['header'] = None
    return _KODI_WEB_AUTH['header']

def authRequest(url, payload):
    # outbound JSON-RPC request with peer webserver auth attached when configured
    req = urllib.request.Request(url, data=payload if isinstance(payload, bytes) else json.dumps(payload).encode('utf-8'))
    req.add_header('Content-Type', 'application/json')
    auth = kodiAuthHeader()
    if auth:
        for k, v in auth.items(): req.add_header(k, v)
    return req

def sendJSON(param):
    command = dict(param)
    command["jsonrpc"] = "2.0"
    command["id"] = ADDON_ID
    log('sendJSON param [%s]'%(param))
    response = loadJSON(xbmc.executeJSONRPC(dumpJSON(command)))
    if response.get('error'): log('sendJSON, failed! error = %s\n%s'%(dumpJSON(response.get('error')),command), xbmc.LOGWARNING)
    return response

def getTVshows():
    return sendJSON({"method":"VideoLibrary.GetTVShows","params":{"properties":["file","art","plot","mpaa","imdbnumber"]}}).get('result',{}).get('tvshows', [])
       
def getEpisodes(tvshowid):
    return sendJSON({"method":"VideoLibrary.GetEpisodes","params":{"tvshowid":tvshowid,"properties":["file","season","episode","showtitle","tvshowid","art","plot"]}}).get('result',{}).get('episodes', [])

def getMovies():
    return sendJSON({"method":"VideoLibrary.GetMovies","params":{"properties":["file","year","label","art","plot","mpaa","imdbnumber"]}}).get('result',{}).get('movies', [])

def getDirectory(path):
    return sendJSON({"method":"Files.GetDirectory","params":{"directory":path,"media":"files"}}).get('result',{}).get('files', [])

def removeEpisode(episodeid):
    return sendJSON({"method":"VideoLibrary.RemoveEpisode","params":{"episodeid":episodeid}}).get('result') == "OK"

def removeMovie(movieid):
    return sendJSON({"method":"VideoLibrary.RemoveMovie","params":{"movieid":movieid}}).get('result') == "OK"

def refreshTVshow(tvshowid, ignorenfo=True, includeEpisodes=True):
    return sendJSON({"method":"VideoLibrary.RefreshTVShow","params":{"tvshowid":tvshowid,"ignorenfo":ignorenfo,"refreshepisodes":includeEpisodes}}).get('result') == "OK"

def refreshMovie(movieid, ignorenfo=True):
    return sendJSON({"method":"VideoLibrary.RefreshMovie","params":{"movieid":movieid,"ignorenfo":ignorenfo}}).get('result') == "OK"


           
