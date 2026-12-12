# Hosting a Ship Lab worker

The worker runs next to the site service, on the same machine: it listens on `127.0.0.1` only, and the
site service is its only client. These steps are generic. Use your own paths and user names.

## 1. The code and Python

Python 3.12 or newer, with no packages beyond the standard library.

```sh
sudo useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin shiplab
sudo git clone https://github.com/subspace-foundation/ship-lab /opt/ship-lab
```

Run the worker from the checkout. The `render` kind finds the vendored ship kit in `vendor/ship_kit`.

## 2. Blender (for `render` and `tripo`)

```sh
sudo deploy/install-blender.sh /opt/blender
```

This downloads the pinned release from blender.org, checks its SHA-256, and unpacks it. The last line it
prints is the program's path. Set `SHIPLAB_BLENDER` to that path. Blender needs a few shared libraries
even when it renders without a screen. On Debian or Ubuntu:

```sh
sudo apt-get install --no-install-recommends libxi6 libxxf86vm1 libxfixes3 libxrender1 libgl1 libegl1 \
  libxkbcommon0 libsm6 libice6 libx11-6 libxext6
```

Without Blender the worker still runs. Render jobs then answer `503`, and `/health` says
`"blender": false`.

## 3. Keys and caps (only for paid kinds)

Paid generation stays off until a provider's key and both caps are set. Put them in a file only root can
read, such as `/etc/shiplab/env` (mode `0600`):

```sh
SHIPLAB_PIXELLAB_KEY=...
SHIPLAB_TRIPO_KEY=...
SHIPLAB_DAILY_CAP_USD=...
SHIPLAB_MONTHLY_CAP_USD=...
```

Leave out what you don't use. Never commit this file, and never pass it to anything but the worker. The
worker gives Blender an environment without any key.

## 4. The service

```sh
sudo cp deploy/shiplab.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now shiplab
curl -s http://127.0.0.1:8790/health
```

The sample unit caps memory (`MemoryMax`) and tasks (`TasksMax`), and shuts the service away from the rest
of the system. Run **one worker per state folder**: the one-paid-call-at-a-time lock, the gap between paid
calls and the one-render-at-a-time lock are held in the process, and only the ledger is shared.

Point the site service at `http://127.0.0.1:8790`.

## 5. Updating

```sh
cd /opt/ship-lab && sudo git pull --ff-only && sudo systemctl restart shiplab
```

If `deploy/install-blender.sh` pins a new release, run it again and update `SHIPLAB_BLENDER`.
