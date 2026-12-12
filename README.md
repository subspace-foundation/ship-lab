# ship-lab

Ship Lab worker: ship and graphics generation for the SubSpace Foundation Creator Suite.

It is a small HTTP service on the loopback interface. The site service is its only client: the site
checks who is asking and how much they may ask for, and this worker makes the pictures. It is the only
place that holds the paid providers' keys and runs Blender.

This repository has the worker's core: the job API, the paid-call ledger and caps, and a fake provider
for tests. The generators are added one kind at a time (see [Job kinds](#job-kinds)).

Python 3.12 or newer, standard library only. Hosting a copy: [deploy/RUNBOOK.md](deploy/RUNBOOK.md). Licence: GPL-2.0 (it will vendor oss-client's GPL ship kit).

## Running it locally

```sh
python3 -m shiplab                 # listens on 127.0.0.1:8790
python3 -m shiplab --port 9000
```

It listens on a loopback address only (`127.0.0.1` or `::1`) and refuses any other `--host`. It answers
`403` to a request whose `Host` isn't `127.0.0.1`, `localhost` or `[::1]` with its port, and to any request
with an `Origin` header, so a web page in a browser on the same machine can't start jobs. A whole request,
headers and body, must arrive within 30 seconds, however slowly it comes. With no
keys or caps set, every paid kind is refused and the free kinds still work.

Tests make no network requests. The test package refuses any connection off this machine, and CI also
runs them in a network namespace with only the loopback interface:

```sh
env -i PATH=/usr/bin:/bin HOME="$HOME" python3 -m unittest discover -s tests -t .
ruff check . && ruff format --check .
```

## API

Every answer is JSON with `ok`. A refusal also carries `message`, written for the person asking.

| Request | Answer |
|---|---|
| `POST /jobs[?kind=]` `{"kind": ..., ...}` | `202 {"ok": true, "id"}` |
| `GET /jobs/{id}` | `200 {"ok": true, "id", "kind", "state", "result"?, "message"?, "status"?, "batch"?, "ready"?}` |
| `GET /health` | `200 {"ok": true, "kinds": [...], "providers": {"pixellab", "tripo", "blender": bool}}` |

- **`POST /jobs`** queues a job. It answers at once:
  - `400` for a bad request, or when `?kind=` and the body's `kind` differ;
  - `413` for a body over its kind's limit: 3 MB, or 28 MB for `render` (a 20 MB model as base64). A body
    over 3 MB must name its kind in the address (`POST /jobs?kind=render`): the worker takes the limit
    from there before it reads the body, so a request that names no kind is refused at 3 MB unread;
  - `501` for a kind this worker doesn't make;
  - `503` when it's busy.
  A description (`prompt`) is checked here for every kind: at most 500 characters, plain text.
- **`GET /jobs/{id}`** gives the job's `state`:
  - `queued`, then `running`;
  - `done`, with `result`;
  - or `failed`, with `message` and `status` (the HTTP status it would have answered: `429` for a cap or
    the pacing, `503` when paid drawing isn't set up, `502` when the provider failed).

  `batch`, when present, can be sent back in a later job to continue a run of tries. Doing that is free.
  `ready` says whether the next try is instant. A finished job is kept for 30 minutes, then answers `404`.
- **`GET /health`** lists the kinds this worker makes, and which paid providers are set up (a key and both
  caps). `blender` says whether `SHIPLAB_BLENDER` names a program it can run.

## Job kinds

Each kind is one module in `shiplab/kinds/` with `KIND`, `run(body, ctx)` and an optional
`check(body)`. A new kind is a new file. These are planned, one per route of the ship service this
worker is ported from:

| Kind | What it makes | Paid |
|---|---|---|
| `render` | a ship sheet, roll sheet and team colours from an uploaded 3D model (Blender): [below](#render) | no |
| `ship` | a ship: random or from a prompt, creative, Try again from a `batch` | prompt: PixelLab |
| `front` | a ship sheet with another frame as its front | no |
| `graphic` | a stock graphic: recolor, new, picture, prompt, restyle | prompt and restyle: PixelLab |
| `turn` | a sheet turned or relit | no |
| `part` | one part of a HUD icon, drawn to size | PixelLab |
| `tripo` | a 3D ship from a prompt, rendered by Blender | Tripo (a re-render is free) |

## render

Send it to `POST /jobs?kind=render`, since a model can be over 3 MB.

```json
{"kind": "render", "format": "glb", "model": "<base64, at most 20 MB>",
 "front": 0, "nose": "auto", "up": "auto", "tilt": 0, "camera": "ortho",
 "palette": 0, "outline": "#101018", "tints": {"red": "#e04040"}, "roll": true}
```

Only `format` and `model` are needed. The result is
`{"sheet", "roll"?, "tints"?: {"red": {"sheet", "roll"?}}}`, each a base64 PNG: a sheet is 360x144
(40 frames of 36 px), and a roll sheet is 360x1440 (10 roll angles of 40 frames).

| Option | Meaning |
|---|---|
| `format` | `glb`, `gltf` or `obj` |
| `front` | the frame (0-39) that becomes the front, frame 0 |
| `nose`, `up` | which way the model's nose and top point, if `auto` guesses wrong |
| `tilt` | degrees the camera leans from straight down (0-45) |
| `camera` | `ortho`, or `perspective` (rolls read better) |
| `palette` | 0 (off) or 2-256 colours shared by every frame |
| `outline` | a 1-pixel outline colour |
| `tints` | up to 4 team colours, recolouring the model's `tint` material |
| `roll` | also make the roll sheet |

The worker renders with the ship kit from oss-client, vendored unchanged in `vendor/ship_kit`
(see its `SOURCE.md`). The model is checked before Blender sees it:
- a .glb or .gltf may not refer to any file (its data must be inside it);
- an .obj loses its `mtllib` lines.

Blender runs:
- with `--factory-startup` and `--disable-autoexec`, under `nice`;
- in a folder of its own that is removed afterwards;
- with no keys in its environment;
- one render at a time;
- with a time limit: 180 s for one sheet, plus 90 s for each further sheet's worth of frames (a roll sheet
  counts as ten). A job may ask for at most 22 sheets' worth: with a roll sheet, at most one team colour.

Rendering again (other options, or after a failure) is another free job. The site keeps the model.

## Paid calls

Paid generation is for the zone's admins. They publish what they keep to the Foundry themselves. The
site service decides who may ask. The worker's own rules are a backstop, so a mistake upstream can't
spend past the caps:

- A provider is **off** unless its key, `SHIPLAB_DAILY_CAP_USD` and `SHIPLAB_MONTHLY_CAP_USD` are all set.
- **Ledger first.** Before every paid call, one JSON line (provider, endpoint, estimated USD, job id, UTC
  time) is appended to `paid-ledger.jsonl` and fsynced. If it can't be written, no call is made. Rows are
  never removed, so a call that fails still counts.
- **Caps.** Today's and this month's estimated spend (UTC), with this call, must stay within the caps.
  Tripo models also have a daily count of their own.
- **Pacing.** One paid call at a time, and 15 seconds from the end of one to the start of the next. A call
  that would break either is refused (`429`), not queued.
- **One process per state folder.** The one-call-at-a-time lock and the gap live in the process; only the
  ledger is shared. Two workers on one state folder would each keep their own pacing.
- The estimated cost of each endpoint is a table in `shiplab/paid.py`. An endpoint missing from it is
  never called.

## Environment

Names only; set them in the service's environment (a systemd `EnvironmentFile`, say), never in this
repository.

| Variable | Meaning |
|---|---|
| `SHIPLAB_PIXELLAB_KEY` | PixelLab API key |
| `SHIPLAB_TRIPO_KEY` | Tripo API key |
| `SHIPLAB_DAILY_CAP_USD` | estimated spend allowed per UTC day, all providers |
| `SHIPLAB_MONTHLY_CAP_USD` | estimated spend allowed per UTC month |
| `SHIPLAB_TRIPO_DAILY_CAP` | Tripo models per UTC day (default 5) |
| `SHIPLAB_STATE_DIR` | where the ledger lives (default systemd's `STATE_DIRECTORY`, else `./state`) |
| `SHIPLAB_BLENDER` | the Blender program the render kinds run (`deploy/install-blender.sh` installs the pinned one) |

The keys are read from the environment only. They are never logged and never returned.
`shiplab.env.scrubbed_env()` gives a child process (Blender) an environment without any
`SHIPLAB_*KEY`, nor anything else named like a secret.
