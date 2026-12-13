# The trackers' solver (solver.py): Cloudflare's challenge (FlareSolverr's /v1) and a site's own Turnstile gate
# (/gate) in invisible-playwright's Firefox, the one that passes them where Chrome under automation gets Turnstile's
# 600010. trackers.flaresolverr in kino.yml is http://solver:8191. The versions are pinned: invisible-core seals the
# Firefox build it downloads, so the browser is the one it was checked with.
FROM python:3.13-slim-trixie
ENV XDG_CACHE_HOME=/cache PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=8191 HOME=/home/solver
# Firefox's own libraries come with it; the system's ones it wants: GTK 3, X11's, ALSA, D-Bus, fonts, and Xvfb: its
# headless mode draws on a virtual screen (a real one, not Firefox's own headless, which sites tell apart). Out of what
# they pull: Mesa's GPU drivers with the LLVM they need (~200 MB; Firefox's WebGL is the fingerprint's own, it passes
# Turnstile without them) and GNOME's icons, with --force-depends (the image is never updated with apt inside).
# One layer with the browser and its owner: a chown in a later layer would copy the 600 MB again.
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends tini curl ca-certificates xvfb xauth fonts-liberation fonts-dejavu-core \
      libgtk-3-0t64 libasound2t64 libx11-xcb1 libxcomposite1 libxcursor1 libxdamage1 libxi6 libxrandr2 libxtst6 \
      libdbus-1-3 libpci3 >/dev/null \
 && dpkg --purge --force-depends mesa-libgallium adwaita-icon-theme $(dpkg-query -W -f='${Package} ' 'libllvm*' 'libz3-*') >/dev/null \
 && rm -rf /var/lib/apt/lists/* \
 && pip install -q --no-cache-dir --root-user-action=ignore invisible-playwright==0.47.1 invisible-core==58.56.0 \
      aiohttp==3.13.* \
 && useradd -u 1000 -m -d /home/solver solver \
 && mkdir -p /cache && chown solver /cache \
 && su solver -s /bin/sh -c "XDG_CACHE_HOME=/cache python -m invisible_playwright fetch" >/dev/null
COPY solver.py /app/solver.py
USER solver
WORKDIR /app
EXPOSE 8191
HEALTHCHECK --interval=1m --timeout=10s --start-period=1m --start-interval=5s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT}/health" >/dev/null || exit 1
ENTRYPOINT ["tini", "--", "python", "/app/solver.py"]
