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
from urllib.parse import unquote

NETWORK_PROTO = ('smb://', 'nfs://', 'ftp://', 'dav://', 'sftp://')

def tlog(msg, level=xbmc.LOGDEBUG):
    log('TextureManager: %s' % msg, level)

def _unwrapImageURL(url):
    u = (url or '').strip()
    if u.lower().startswith('image://'):
        u = u[8:].rstrip('/')
        if '@' in u:
            prefix, rest = u.split('@', 1)
            if '%' not in prefix and '/' not in prefix:
                u = rest
        u = unquote(u)
    return u

def getTextures():
    return sendJSON({"method": "Textures.GetTextures"}).get('result', {}).get('textures', [])

def removeTexture(textureid):
    return sendJSON({"method": "Textures.RemoveTexture", "params": {"textureid": textureid}}).get('result') == "OK"

def _libraryArtURLs():
    urls = set()
    def _add(art_dict):
        for v in (art_dict or {}).values():
            if v:
                urls.add(v)
                urls.add(_unwrapImageURL(v))
    try:
        for movie in (sendJSON({"method": "VideoLibrary.GetMovies", "params": {"properties": ["art"]}}).get('result', {}).get('movies', [])):
            _add(movie.get('art'))
        for show in (sendJSON({"method": "VideoLibrary.GetTVShows", "params": {"properties": ["art"]}}).get('result', {}).get('tvshows', [])):
            _add(show.get('art'))
        for season in (sendJSON({"method": "VideoLibrary.GetSeasons", "params": {"properties": ["art"]}}).get('result', {}).get('seasons', [])):
            _add(season.get('art'))
        for ep in (sendJSON({"method": "VideoLibrary.GetEpisodes", "params": {"properties": ["art"]}}).get('result', {}).get('episodes', [])):
            _add(ep.get('art'))
        for artist in (sendJSON({"method": "AudioLibrary.GetArtists", "params": {"properties": ["art"]}}).get('result', {}).get('artists', [])):
            _add(artist.get('art'))
        for album in (sendJSON({"method": "AudioLibrary.GetAlbums", "params": {"properties": ["art"]}}).get('result', {}).get('albums', [])):
            _add(album.get('art'))
    except Exception as e:
        tlog('libraryArtURLs error: %s' % e, xbmc.LOGWARNING)
    return urls

def _isNetworkPath(url):
    return any((url or '').lower().startswith(p) for p in NETWORK_PROTO)

def prune(dry_run=True, pause_cb=None, textures=None):
    delete_files = REAL_SETTINGS.getSettingBool('Texture_Delete_Files') and not REAL_SETTINGS.getSettingBool('Dry_Run_Enabled')
    referenced = _libraryArtURLs()
    removed = 0
    rows = getTextures() if textures is None else textures
    for idx, tex in enumerate(rows):
        if pause_cb and idx % 25 == 0 and not pause_cb(): return removed
        if idx % 50 == 49: xbmc.sleep(20)  # yield flash I/O & GIL on SoC systems
        raw_url = tex.get('url') or ''
        tid = tex.get('textureid') or tex.get('id')
        url = _unwrapImageURL(raw_url)
        if not _isNetworkPath(url): continue
        if url in referenced or raw_url in referenced: continue
        if dry_run:
            tlog('prune [DRY RUN] would remove: %s' % raw_url)
        elif tid and removeTexture(tid):
            removed += 1
            tlog('prune removed texture id %s: %s' % (tid, raw_url))
            if delete_files and tex.get('cachedurl'):
                path = 'special://thumbnails/%s' % tex.get('cachedurl').lstrip('/\\')
                if xbmcvfs.exists(path):
                    xbmcvfs.delete(path)
                    tlog('prune deleted file: %s' % path)
    if dry_run: tlog('prune [DRY RUN] complete')
    return removed

def recache_missing(dry_run=True, pause_cb=None, textures=None, removed_ids=None):
    removed = 0
    rows = getTextures() if textures is None else textures
    for idx, tex in enumerate(rows):
        if pause_cb and idx % 25 == 0 and not pause_cb(): return removed
        if idx % 50 == 49: xbmc.sleep(20)  # yield flash I/O & GIL on SoC systems
        cachedurl = tex.get('cachedurl')
        if not cachedurl: continue
        tid = tex.get('textureid') or tex.get('id')
        path = 'special://thumbnails/%s' % cachedurl.lstrip('/\\')
        if xbmcvfs.exists(path): continue
        if dry_run:
            tlog('recache [DRY RUN] would remove stale row: %s' % tex.get('url'))
        elif tid and removeTexture(tid):
            removed += 1
            if removed_ids is not None:
                removed_ids.add(tid)
            tlog('recache removed stale row id %s: %s' % (tid, tex.get('url')))
    if dry_run: tlog('recache [DRY RUN] complete')
    return removed

def maintenance(dry_run=True, pause_cb=None):
    textures = getTextures()
    removed_ids = set()
    stale = recache_missing(dry_run=dry_run, pause_cb=pause_cb, textures=textures, removed_ids=removed_ids)
    surviving = [t for t in textures if (t.get('textureid') or t.get('id')) not in removed_ids] if removed_ids else textures
    orphans = prune(dry_run=dry_run, pause_cb=pause_cb, textures=surviving)
    return stale, orphans

def cache_stats():
    textures = getTextures()
    total = 0
    for tex in textures:
        cachedurl = tex.get('cachedurl')
        if not cachedurl: continue
        try:    total += xbmcvfs.Stat('special://thumbnails/%s' % cachedurl.lstrip('/\\')).st_size()
        except: pass
    return len(textures), total

def format_size(nbytes):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if nbytes < 1024: return '%.1f %s' % (nbytes, unit)
        nbytes /= 1024.0
    return '%.1f TB' % nbytes
