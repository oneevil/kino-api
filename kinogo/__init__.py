"""KinoGo's own workers beside kinoapi's: the trackers' catalog walk.

Run under kinoapi's worker gate (``python -m kinogo.gate <job>``): our jobs are added to its list, its
supervisor starts, stops and restarts them from config/kino.yml as it does its own. kinoapi's scripts are not
changed; this package only imports them.
"""
