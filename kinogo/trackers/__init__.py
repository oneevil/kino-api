"""The trackers KinoGo walks: their drivers, by id."""

from __future__ import annotations

from typing import Any

from .bitru import Bitru
from .kinozal import Kinozal
from .lostfilm import LostFilm
from .megapeer import Megapeer
from .nnmclub import NNMClub
from .pornolab import PornoLab
from .rutor import Rutor
from .rutracker import RuTracker
from .selezen import Selezen
from .tapochek import Tapochek
from .teamhd import TeamHD
from .torrentby import TorrentBy
from .ultradox import Ultradox

DRIVERS: dict[str, Any] = {
    d.info.id: d
    for d in (Rutor(), Megapeer(), Bitru(), NNMClub(), Selezen(), RuTracker(), Kinozal(), LostFilm(), Tapochek(),
              TeamHD(), PornoLab(), TorrentBy(), Ultradox())
}
