#   Copyright (C) 2025 Lunatixz
#
#
# This file is part of Smartplaylist Generator.
#
# Smartplaylist Generator is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# Smartplaylist Generator is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with PseudoTV Live.  If not, see <http://www.gnu.org/licenses/>.
#
# -*- coding: utf-8 -*-
from globals import *
from kodi    import Kodi

class Service():
    def __init__(self):
        self.log('__init__')
        self.monitor = MONITOR()
        self.kodi    = Kodi()
        
            
    def log(self, msg, level=xbmc.LOGDEBUG):
        return log('%s: %s'%(self.__class__.__name__,msg),level)
        
        
    def _is_busy(self):
        return (self.kodi.getInfoBool('Playing', 'Player') or
                self.kodi.getInfoBool('IsScanningVideo', 'Library') or
                self.kodi.getInfoBool('IsScanningMusic', 'Library'))


    def _start(self, startup_delay=60):
        # Let Kodi finish booting skins/services before first background run.
        if startup_delay > 0 and self.monitor.waitForAbort(startup_delay):
            return
        while not self.monitor.abortRequested():
            hours = REAL_SETTINGS.getSettingInt('Run_Every_Hours')
            if hours <= 0:
                if self.monitor.waitForAbort(3600): break
                continue
            if self._is_busy():
                self.log('_start, Kodi busy (playing/scanning), deferring')
                if self.monitor.waitForAbort(300): break
                continue
            self.log('_start, Starting %s Service'%(ADDON_NAME))
            self.kodi.executebuiltin('RunScript(special://home/addons/%s/resources/lib/default.py, Run_All)'%(ADDON_ID))
            if self.monitor.waitForAbort(hours * 3600): break


if __name__ == '__main__': Service()._start()
