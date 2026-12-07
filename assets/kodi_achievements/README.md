# Kodi Achievements

**Xbox-style achievements for Kodi.** Play your library, earn achievements, climb the
leaderboard — 461 achievements worth 37,295 points across movies, TV, music, games, PVR,
Kodi features and the Kodi community.

When an achievement unlocks you get a console-style toast deck: your newest badge up front
with the rest stacked behind it, cycling through title, score and description. Progress
lives behind a full achievement wall inside Kodi — every category,
earned dates, and how far along the locked ones are — plus a public leaderboard and player
walls on the Kodi forum website.

---

## Features

- **461 achievements** in 29 sections — play counts, marathons, genres, decades,
  franchises, formats, library milestones, forum activity, donations and rare exclusives
- **Unlock notifications** — a top-right toast deck: newest badge up front, the
  others stacked behind it, cycling title, score and description (mockable via
  `--toast-demo`, see DESIGN.md)
- **Achievement wall** — browse all achievements by section; locked ones are dimmed,
  earned ones show their unlock date, header shows your name, score and progress
- **Server-verified scoring** — the client only reports playback facts; the server computes
  every counter, timestamp and unlock (fake data is rejected by plausibility checks)
- **Leaderboard & player walls** — a live leaderboard view inside the add-on (click a name
  to open *their* unlock wall), plus the public forum leaderboard; the default theme's
  player view shows the other player's **earned** achievements with dates and score, and
  the optional Luckiest theme swaps your whole wall to their view (locked tiles dimmed).
  The website player page lists every achievement, earned bright and locked dimmed.
- **Table Drop screensaver** - achievement badges rain down and pile up on screen
  (Settings → Screensaver → Kodi Achievements): tiles keep their original aspect,
  estuary drops them on a black plate, luckiest on its blue field.
- **Offline support** - playback continues to count while offline via a sealed local queue,
  accepted only within server-observed offline windows
- **Optional Trakt link & privacy** — if you link Trakt, your Kodi device sends
  only read-only (`scope=read`) OAuth device-flow and GET requests to Trakt to
  read your profile, watch history, ratings, and public show/movie/trending
  metadata (nothing is ever written or scrobbled to Trakt, and your token stays
  on your device). Disconnect anytime in **Kodi Achievements → Settings →
  Trakt** (clear/unlink) or **Trakt.tv → Settings → Connected Apps**.
- **Public by default, with controls:** forum members and registered players
  see your leaderboard row and earned badges. `Opt out` (help thread) hides
  both from everyone but you - you keep your wall, but you leave the
  leaderboard and can no longer earn its rank badges (top10, champion);
  `Opt in` restores public. `Unenroll confirm` permanently deletes your stats,
  leaderboard entry and wall.
- **How verification works (generally):** claimed progress is spot-checked
  against public records - your own Trakt profile for video, Apple's public
  catalog for music. The server never stores third-party tokens; the details of
  the checks stay private so they cannot be gamed (internal specifics live in
  `docs/SECURITY-ASSESSMENT.md`).
- **No personal data** — no email addresses, no IP storage, no passwords, ever

## Installation

> In development. Not yet published to the official Kodi repository.

**Team/forum operators:** see [`docs/DEPLOY.md`](docs/DEPLOY.md) — step-by-step setup,
verified by the hourly `ka_health` task log.

Manual install (test builds): copy `script.kodi.achievements/` into your Kodi
`addons/` directory (or install from zip), then restart Kodi. All 461 badges ship with finished artwork.

## Getting started (in Kodi)

Run the add-on — **the wall opens even before you register**: every achievement
renders dim/locked with your score at zero, so you can browse the full catalog
first. On first run a **Fair-Play terms screen** (the add-on's own textviewer
window) appears once — read and agree before the wall opens.

1. **Add-ons → Program add-ons → Kodi Achievements → Settings** and set your **forum username**.
2. Open the wall. **Press BACK once and the in-window menu opens** (MENU or a left mouse
   click open the same menu) — choose **Register with the Kodi forum**: you get a one-time
   code (valid 10 minutes) plus a QR code. **Press BACK twice quickly to exit** the wall
   (with the menu open, the first BACK just closes it).
3. Scan the QR with your phone — it opens a forum confirm page; sign in and press
   *Link my Kodi device*. The add-on notices the confirmation and finishes
   registration itself (no public code posts).
4. Play something — achievements start tracking immediately. Optional: link **Trakt**
   from that same menu for cross-verified achievements.

One account keeps **one active device**: registering a second Kodi replaces the
first — the old device is signed out on its next sync and told to re-register.

**Multiple users on one Kodi (profiles):** Kodi profiles each carry their own
add-on settings *and* their own add-on data folder — which is where this add-on
keeps its bearer token, vault and offline queue. So every family member sets
their own forum username, registers their own account and links their own
Trakt; the service reads the active profile's identity on every request,
so switching profiles hands the earn pipeline to the next player. (One profile
is active at a time per Kodi, and a household registering several accounts in
one evening fits the server's 5 registration starts/hour per-IP gate.)

**Themes:** the add-on ships two looks. **Estuary** (flat, skin-matching, default) and
**Luckiest** (the illustrated theme with its own backgrounds, mustard progress slices and the
custom LuckiestGuy typeface — selecting it installs fonts into the skin once and reloads
the UI). Toggle in settings: *Estuary-style theme (off = luckiest)*.

Settings: forum username, sync interval (2-60 min), offline queue toggle, theme.
Trakt linking lives in the **Optional** settings group; the token itself is kept
in the add-on's vault, never in settings.xml.

A few achievements have quiet cooling-off periods after burst activity (skin-hopping,
rapid settings changes) — the add-on simply tells you when something is too soon to earn;
it never shows schedules or timers.

## Achievement gallery

Every achievement with artwork, title, description and score:
[`docs/ACHIEVEMENTS_GALLERY.md`](docs/ACHIEVEMENTS_GALLERY.md)

The catalog **master** (ids, names, descriptions, points, categories) is
[`script.kodi.achievements/resources/catalog.json`](script.kodi.achievements/resources/catalog.json) —
edit it directly, then `python achievements-artgen/build_catalog.py` regenerates
[`docs/ACHIEVEMENTS.md`](docs/ACHIEVEMENTS.md) (a read-only view) and `gen_gallery.py` the gallery.
Ids are stable API values — never rename them; names and descriptions are display copy.

## Demo & screenshots

A **click-through demo** of the forum pages lives in `docs/thread/` - clone the
repo and open `docs/thread/forum_index.html`: forum landing page → trophy →
leaderboard → every player’s achievement wall → back. Every page is
byte-verified against the shipped render functions:
`php docs/thread/verify_previews.php` must print `ALL GREEN`.

The in-addon shots are live 1920x1080 captures of the running add-on
(JSON-RPC driven; capture tool listed in `docs/DEPLOY.md`); the forum-page shots are rendered
from the shipped view functions:

<img src="docs/thread/estuary_wall.png" width="400"> <img src="docs/thread/luckiest_wall.png" width="400">

<img src="docs/thread/estuary_toast.png" width="400"> <img src="docs/thread/luckiest_toast.png" width="400">

<img src="docs/thread/estuary_leaderboard.png" width="400"> <img src="docs/thread/luckiest_leaderboard.png" width="400">

<img src="docs/thread/leaderboard.png" width="400"> <img src="docs/thread/player.png" width="400">

## Repository layout

| Folder | Contents |
|---|---|
| `script.kodi.achievements/` | The Kodi script add-on: entry point, background service, achievement wall, bundled catalog and artwork masters |
| `mybb-plugin/kodi_achievements/` | PHP backend for forum.kodi.tv: JSON API, leaderboard web pages, database schema, test suites |
| `achievements-artgen/` | Artwork pipeline: generation, verification, catalog/gallery builders, batch runner |
| `qa/` | Offline quality gates — lint, tests, security scan, artwork integrity |
| `docs/` | `thread/` - forum-thread previews, the **click-through demo** (`forum_index.html`), reviewer screenshots (wall/toast/leaderboard/player, both themes) and their generators |
| *(repo root)* | `docs/ACHIEVEMENTS.md` (generated catalog view), `docs/ACHIEVEMENTS_GALLERY.md`, `docs/DESIGN.md` (architecture), `docs/CODEPLAN.md` (implementation plan), `docs/DEV.md` (script index — what every custom tool does), `docs/UNLOCKS.md` (per-achievement earn status), `docs/ANTI-CHEAT.md` (anti-cheat & verification measures), `docs/SECURITY-ASSESSMENT.md` (threat matrix + test evidence), `docs/FORUM-IMPACT.md` (forum load + security assessment), `docs/DEPLOY.md` (operator guide) |

## Development

Maintenance recipes + the full per-script reference for the team:
[`docs/DEPLOY.md`](docs/DEPLOY.md) § *Maintaining the project*.

```bash
# all quality gates (lint, tests, security scan, kodi-addon-checker, art, docs)
python qa/qa.py

# regenerate the docs/ACHIEVEMENTS.md view + meta after editing catalog.json (the master)
python achievements-artgen/build_catalog.py

# rebuild the achievement gallery page
python achievements-artgen/gen_gallery.py

# mirror artwork for the forum website (never hand-edit web/images)
python utilities/sync_art.py                                # --check for verification only

# backend test suites
php mybb-plugin/kodi_achievements/tests/security_test.php
php mybb-plugin/kodi_achievements/tests/engine_test.php
php mybb-plugin/kodi_achievements/tests/audit_test.php
php mybb-plugin/kodi_achievements/tests/coverage_audit.php
```

## Packaging

- Addon id: `script.kodi.achievements` (`xbmc.python.script` + `xbmc.service`).
- Published repository packages ship the artwork as loose PNGs, palette-quantized
  at packaging time to keep the zip small (repo masters stay full quality).
- Forum website artwork is a generated mirror — always regenerate with `sync_art.py`.

## Security & privacy

The backend is designed to the principles detailed in `docs/DESIGN.md` (§10 hardening,
§13 threat matrix): server-authoritative scoring · no personal data stored (no emails,
no IPs) · hashed, timing-safe tokens · rate-limited endpoints · prepared statements only ·
read-only, indexed forum database access · soft-flag anti-cheat (invalid data is rejected;
accounts are never automatically banned) · no third-party credentials ever stored server-side.

**How unlocks are verified — three tiers.** **Tier 1, local playtime physics:** the server
builds every counter and timestamp from its own session record (coverage, wall time,
heartbeat gaps, daily caps) — a client claim never scores by itself. **Tier 2, the public
Trakt fact cache:** a cache of public Trakt facts the ADD-ON fetches (client id only — *no
account link needed*) and posts to the server; the server folds them over finishes tier 1
already verified, which supplies genre, community-rating, runtime and episode facts. The
four rating achievements need no linked account either — they are checked against those
Trakt **community** scores alone (never personal or Kodi ratings). **Tier 3, linked
Trakt:** a player who links their account gets watch-history ids and activity cross-checked
against their real history — the token is used transiently and never stored. On top of
that, Kodi library/state counters start from a first-sight baseline and are capped by
daily deltas. The server's own outbound calls are limited to a **random source audit**:
5% of clean and 100% of flagged submissions are re-read from the public source
(`src/Audit.php`); a mismatch drops the batch and starts the penalty ladder.

Full mechanism guide: [`docs/ANTI-CHEAT.md`](docs/ANTI-CHEAT.md).

The forum-side load model and full security assessment are documented in
[`docs/FORUM-IMPACT.md`](docs/FORUM-IMPACT.md); the earn-system threat model, gate inventory and
test evidence live in [`docs/SECURITY-ASSESSMENT.md`](docs/SECURITY-ASSESSMENT.md) (updated whenever
an earn path changes).

## Support

Questions, bug reports or feedback: the
[Kodi forum support thread](https://forum.kodi.tv/showthread.php?tid=389212).

## Project history & credits

This project was first started more than five years ago, and for most of that time the
achievement artwork was its single biggest hold-up — the concept sat in limbo until the
artwork landed and the system was built around it.

Kodi Achievements uses Trakt but is not endorsed or certified by Trakt.

## License

GPL-3.0-or-later (see `addon.xml`).
