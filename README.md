<p align="center"><img src="docs/logo.png" width="128" alt="AnimWall logo"></p>

# AnimWall

Animated (video) wallpapers for **GNOME on Wayland**, built to cost the GPU
almost nothing.

## Features

- **Video wallpaper** behind every window, on every workspace. Clicks go
  through it.
- **Live video in the overview**: workspace previews show the playing video
  without decoding it a second time.
- **Parallax effect**: the wallpaper follows the mouse slightly and slides
  when you switch workspaces.
- **Playlist**: a new video every N minutes (in order or shuffled), with a fade.
- **Day and night**: another video in the evening, switched with a fade.
- **One video per screen** on multi-monitor setups.
- **Playback speed** from 0.25× (slow motion) to 2×, **random start**, and a
  **darken** slider for readable desktop icons.
- **Quick Settings button** (top-right menu): turn on/off, pause, next video,
  open AnimWall.
- **Keyboard shortcuts**: <kbd>Super</kbd>+<kbd>Alt</kbd>+<kbd>N</kbd> next
  video, <kbd>Super</kbd>+<kbd>Alt</kbd>+<kbd>P</kbd> pause/resume.
- **Add from a link** (YouTube…, with `yt-dlp`): downloaded without sound,
  then optimized automatically if needed.
- **Drag and drop** videos onto the app window; **animated preview** when
  hovering a video in the library.

## Why it is light

| Technique | Effect |
|---|---|
| VA-API hardware decoding (`vah264dec`…) | The video is decoded by the card's dedicated video block, not by the 3D units or the CPU |
| Zero-copy DMABuf + `GtkGraphicsOffload` | The decoded frame goes straight to the compositor, no copy or conversion |
| One playback per video | Screens showing the same video share it; the overview reuses the frame already decoded |
| Capped frame rate (`videorate`) | Fewer frames = less work for the compositor |
| No audio stream | Neither decoded nor played |
| Per-screen automatic pause | Maximized or fullscreen window, locked screen, on battery, game started with GameMode, chosen app open (Steam games, Zoom, OBS…) |
| "Optimize for GPU" | Re-encodes the video to H.264 at screen size and the right frame rate (hardware encoder when possible) |
| Low priority (`nice 10`) | The wallpaper always comes after your apps |

Measured on a Radeon RX 580, 1080p 30 fps video: GPU load identical to the
desktop without an animated wallpaper (within measurement noise), about 4% of
one CPU core.

> Tip: VP9/AV1 videos (often the ones from YouTube) are not hardware decoded
> by many cards. The app flags them ("⚠ CPU decoding"): use
> **Optimize for GPU**.

## Compatibility

- **GNOME Shell 45 to 51**, **Wayland** session.
- GTK 4.14 and libadwaita 1.5 at least (GNOME 46 and later ship them).
- The installer detects your distribution from `/etc/os-release` (derivatives
  included) and installs the dependencies on:

| Family | Examples | Note |
|---|---|---|
| Arch | Arch, EndeavourOS, CachyOS, Manjaro | tested |
| Debian | Ubuntu 24.04+, Debian 13+, Pop!_OS, Zorin | |
| Fedora | Fedora Workstation 40+, Nobara | H.264 hardware decoding: RPM Fusion + `mesa-va-drivers-freeworld` |
| openSUSE | Tumbleweed | full H.264 decoding: Packman repository |
| Void | Void Linux (GNOME) | |

On any other distribution, the installer tells you what is missing.

## Install

### One command

```sh
curl -fsSL https://github.com/KakorOnTop/Animwall/archive/refs/heads/main.zip -o animwall.zip && unzip -q animwall.zip && cd Animwall-main && chmod +x install.sh && ./install.sh

```

This downloads the latest version and opens the installer. Add
`-s -- -c` after `bash` to stay in the terminal.

### From the downloaded folder

Download the archive
([.tar.gz](https://git.example.com/owner/animwall/archive/main.tar.gz) ·
[.zip](https://git.example.com/owner/animwall/archive/main.zip)), extract it,
then from that folder:

```sh
./install.sh
```

The **graphical installer** opens: it shows the detected distribution, checks
your system, installs the missing packages (your password is asked) and then
AnimWall.

To do everything **in the terminal**, add `-c`:

```sh
./install.sh -c             # asks questions
./install.sh -c --yes       # no questions
./install.sh -c --no-deps   # does not install system packages
```

AnimWall is installed for your user only:

| What | Where |
|---|---|
| App | `~/.local/share/animwall/app/` |
| Commands | `~/.local/bin/animwall`, `~/.local/bin/animwall-renderer` |
| GNOME extension | `~/.local/share/gnome-shell/extensions/animwall@animwall/` |
| Launcher and icon | `~/.local/share/applications/`, `~/.local/share/icons/hicolor/` |
| Settings | `~/.config/animwall/config.json` |
| Videos | `~/.local/share/animwall/library/` |

GNOME on Wayland only loads a new extension when the session starts:
**log out and back in**. Then open **AnimWall** from the applications menu,
add a video with **+** (or 🔗 for a link, or drop it on the window) and click
it.

If the extension does not start by itself:

```sh
gnome-extensions enable animwall@animwall
```

### Uninstall

```sh
./install.sh --remove      # graphical
./install.sh -c --remove   # terminal
```

Your original wallpaper is restored. Settings in `~/.config/animwall` are kept.

## Hosting the downloads

The download links and `get.sh` point to your Git server. After putting it
behind a domain, write its address everywhere with:

```sh
tools/set-domain.sh https://git.mydomain.com/owner/animwall
```

Gitea and Forgejo serve `…/archive/main.tar.gz`, `…/archive/main.zip` and
`…/raw/branch/main/get.sh` by themselves; the repository must be public for
downloads without an account. The website is the single file
`docs/index.html` (plus `docs/logo.png` and `docs/favicon.png`).

## How it works

```
 ┌──────────────┐  writes  ┌──────────────────────────┐
 │ AnimWall     │ ───────► │ ~/.config/animwall/      │
 │ (app)        │          │        config.json       │
 └──────────────┘          └────────────┬─────────────┘
                                        │ watches
                            ┌───────────▼─────────────┐
                            │ GNOME Shell extension   │
                            │ animwall@animwall       │
                            └───────────┬─────────────┘
              starts it (trusted        │  hidden screens,
              Wayland client), puts     │  next video
              its windows below         ▼  (standard input)
              everything      ┌──────────────────────┐
                              │ animwall-renderer    │
                              │ GStreamer + GTK4     │
                              └──────────────────────┘
```

On GNOME Wayland an app cannot put itself behind the other windows: the
extension starts the renderer, turns its windows into "desktop" windows
(always below, on every workspace, hidden from Alt+Tab, the dock and the
overview) and decides when to pause. It also copies the video frame into the
overview backgrounds and applies the parallax effect, with no extra work for
the renderer.

The **Matching still image** option sets a frame of the video as the regular
GNOME background, visible on the lock screen (and in the overview when live
video is turned off).

## Files

- `install.sh`: installer (graphical by default, terminal with `-c`)
- `get.sh`: one-command install (downloads the archive, runs `install.sh`)
- `installer/installer_gui.py`: graphical installer
- `animwall/app.py`: GTK4 / libadwaita app
- `animwall/renderer.py`: video renderer
- `animwall/media.py`: thumbnails, probing, optimization (ffmpeg), downloads (yt-dlp)
- `animwall/config.py`: shared configuration
- `extension/animwall@animwall/`: GNOME Shell extension
  - `extension.js`: starts the renderer, places its windows, pauses, shortcuts
  - `liveBackground.js`: live video in the overview
  - `parallax.js`: parallax effect
  - `quickToggle.js`: Quick Settings button
  - `schemas/`: keyboard shortcut settings
- `data/`: launcher and icons
- `docs/index.html`: project website
- `tools/set-domain.sh`: writes your repository address into the links

## Troubleshooting

```sh
# Detected distribution and dependency status
./install.sh --check

# Extension and renderer log
journalctl --user -b -g 'AnimWall|animwall'

# Run the renderer alone (normal window), with statistics
animwall-renderer --video my-video.mp4 --stats
```
