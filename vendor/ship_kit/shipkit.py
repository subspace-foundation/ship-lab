"""Ship kit: renders a 3D model into a SubSpace ship sheet with Blender.

    blender -b --python shipkit.py -- --model ship.glb --out ship.png

See README.md in this folder for every option. In short: the model is
imported, centred, scaled to the frame and turned so its nose points up;
then it is rendered 40 times, turning 9 degrees clockwise each time, under
lights that stay fixed to the screen. Each big render is shrunk to the frame
size with proper filtering and the 40 frames are laid out 10 x 4, the layout
of spec page `ship-visual`. A spinning preview GIF and, if asked, a pack
folder for a zone come out too.

Blender 4.2 or later (tested with Blender 5.3).
"""
import argparse
import math
import os
import shutil
import sys
import tempfile

import bpy
import mathutils
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shipsheet as ss  # noqa: E402

IMPORT_EXT = (".glb", ".gltf", ".obj", ".fbx", ".stl", ".ply", ".blend")
TINT_KEY = "tint"


def log(msg):
    print(f"[ship-kit] {msg}", flush=True)


def fail(msg):
    print(f"[ship-kit] error: {msg}", file=sys.stderr, flush=True)
    sys.exit(2)


# --- arguments -------------------------------------------------------------


def parse_args(argv):
    p = argparse.ArgumentParser(
        prog="blender -b --python shipkit.py --",
        description="Render a 3D model into a SubSpace ship sheet (40 frames, 10 x 4).",
    )
    p.add_argument("--model", help="the 3D model: .glb .gltf .obj .fbx .stl .ply or .blend")
    p.add_argument("--out", help="the sheet PNG to write (default: next to the model, <name>.png)")
    p.add_argument("--frame", type=int, default=36,
                   help="frame size in pixels, 8-1024 (default 36, the stock ship size)")
    p.add_argument("--fill", type=float, default=0.9,
                   help="how much of the frame the ship's widest turn fills, 0.3-1 (default 0.9)")
    p.add_argument("--supersample", type=int, default=8,
                   help="render this many times bigger, then shrink (default 8)")
    # orientation
    p.add_argument("--up", default="auto",
                   help="the model's up axis: auto, +z, -z, +y, -y, +x, -x (default auto: +z, "
                        "unless the model is much taller than it is long, then it is laid down)")
    p.add_argument("--nose", default="auto",
                   help="where the nose points once up is up: auto, +y, -y, +x, -x (default auto)")
    p.add_argument("--turn", type=float, default=0.0,
                   help="extra degrees to turn the ship clockwise, to fine-tune the nose")
    # camera and look
    p.add_argument("--tilt", type=float, default=0.0,
                   help="tilt the camera this many degrees from straight down, for a slightly "
                        "3D classic look (try 20-30; default 0)")
    p.add_argument("--camera", default="ortho", choices=("ortho", "perspective"),
                   help="ortho: flat, every part the same scale (default); perspective: parts "
                        "nearer the camera look bigger, as the classic Bryce templates rendered, "
                        "which makes rolls read better")
    p.add_argument("--fov", type=float, default=30.0,
                   help="field of view in degrees for --camera perspective (default 30; "
                        "wider is stronger)")
    p.add_argument("--bank", type=float, default=0.0,
                   help="roll the ship this many degrees in every frame of the main sheet "
                        "(positive: right wing down; negative: left wing down)")
    p.add_argument("--roll-sheet", action="store_true",
                   help="also write <out>-roll.png, the classic roll sheet: 10 roll angles "
                        "(left 45 to 9, right 9 to 45) of 40 frames each, 10 x 40 frames")
    p.add_argument("--key", type=float, default=3.5, help="key light strength (default 3.5)")
    p.add_argument("--fill-light", type=float, default=0.9, help="fill light strength (default 0.9)")
    p.add_argument("--rim", type=float, default=2.5, help="rim light strength (default 2.5)")
    p.add_argument("--ambient", type=float, default=0.25, help="ambient light (default 0.25)")
    p.add_argument("--exposure", type=float, default=0.0, help="exposure in stops (default 0)")
    p.add_argument("--engine", default="cycles", choices=("cycles", "eevee", "workbench"),
                   help="renderer (default cycles)")
    p.add_argument("--samples", type=int, default=32, help="render samples (default 32)")
    # pixels
    p.add_argument("--alpha", default="crisp", choices=("crisp", "soft"),
                   help="crisp: each pixel fully on or off (default); soft: smooth edges")
    p.add_argument("--alpha-threshold", type=float, default=0.5,
                   help="coverage a pixel needs to be kept with --alpha crisp (default 0.5)")
    p.add_argument("--palette", type=int, default=0,
                   help="reduce to this many colours, shared by all frames (default 0: off)")
    p.add_argument("--outline", default=None,
                   help="draw a 1-pixel outline in this colour, e.g. '#101018' (default off)")
    # team tint
    p.add_argument("--tint", action="append", default=[],
                   help="a team colour, e.g. red=#e04040; repeat for more. Recolours the "
                        "material named 'tint' (or the colour attribute 'tint' used as a mask). "
                        "Writes <out>-<name>.png per colour")
    p.add_argument("--no-base", action="store_true",
                   help="with --tint, skip the untinted sheet")
    # extra outputs
    p.add_argument("--gif", help="preview GIF path (default: <out>.gif)")
    p.add_argument("--no-gif", action="store_true", help="don't write the preview GIF")
    p.add_argument("--pack", help="also write a ship pack folder here, ready for `oss-pack pack`")
    p.add_argument("--pack-id", help="pack id (default ships.<model name>)")
    p.add_argument("--pack-name", help="pack display name")
    p.add_argument("--pack-version", default="1.0.0")
    p.add_argument("--pack-description", help="pack description (default: made up)")
    p.add_argument("--skin-ships", metavar="SHIPS",
                   help="make every sheet in the pack a skin for these ships, e.g. 'warbird' or "
                        "'warbird javelin' (spec page ship-visual, Skins): 36-pixel frames, "
                        "checked so the skin can't hide the ship")
    p.add_argument("--skin-name", help="with --skin-ships, the untinted sheet's name (a tint's "
                                       "sheet is named after the tint)")
    p.add_argument("--sheet-id", type=int, default=1,
                   help="first [[ship_sheet]] id in the pack (default 1); tints follow on")
    p.add_argument("--author", action="append", default=[], help="pack author (repeatable)")
    p.add_argument("--license", default=None, help="pack licence, an SPDX id such as CC0-1.0")
    p.add_argument("--keep-renders", help="keep the big renders in this folder")
    p.add_argument("--make-test-ship", metavar="GLB",
                   help="build the kit's own test fighter, save it as this .glb; renders it "
                        "too if --model is not given")
    g = p.add_argument_group("from a prompt (see README: Ships from a prompt)")
    g.add_argument("--prompt", help="describe the ship; a text-to-3D service makes the model")
    g.add_argument("--provider", default="meshy", choices=("meshy", "tripo", "hunyuan"),
                   help="the service: meshy or tripo (paid, key in MESHY_API_KEY or "
                        "TRIPO_API_KEY), or hunyuan (Hunyuan3D on your own machine, free)")
    g.add_argument("--paid", action="store_true",
                   help="allow paid calls; without it a paid service is never called")
    g.add_argument("--candidates", type=int, default=1,
                   help="models to make and preview, to pick one from (default 1)")
    g.add_argument("--image", help="hunyuan: the picture to make the model from")
    g.add_argument("--resume", metavar="TASK",
                   help="fetch a meshy or tripo task made earlier (already paid for) by its id")
    g.add_argument("--raw-prompt", action="store_true", help="send the words unchanged")
    g.add_argument("--provider-option", action="append", default=[], metavar="KEY=VALUE",
                   help="an extra field for the service's request (repeatable)")
    a = p.parse_args(join_signed_values(argv))
    if not a.model and not a.make_test_ship and not a.prompt and not a.image and not a.resume:
        p.error("--model (or --prompt) is required")
    if (a.prompt or a.image or a.resume) and a.model:
        p.error("give --model or --prompt, not both")
    if not 1 <= a.candidates <= 8:
        p.error("--candidates must be 1-8")
    if not ss.MIN_FRAME <= a.frame <= ss.MAX_FRAME:
        p.error(f"--frame must be {ss.MIN_FRAME}-{ss.MAX_FRAME}")
    if not 0.3 <= a.fill <= 1.0:
        p.error("--fill must be 0.3-1")
    if not 1 <= a.supersample <= 16:
        p.error("--supersample must be 1-16")
    if a.frame * a.supersample > 8192:
        p.error("--frame x --supersample must be at most 8192")
    if not 0 <= a.palette <= 256:
        p.error("--palette must be 0-256")
    if not 5 <= a.fov <= 120:
        p.error("--fov must be 5-120")
    if a.skin_ships:
        try:
            ss.parse_ships(a.skin_ships)
        except ValueError as e:
            p.error(f"--skin-ships: {e}")
        if a.frame != ss.SKIN_FRAME:
            p.error(f"--skin-ships needs --frame {ss.SKIN_FRAME}: a skin is the stock ship size")
        if not a.pack:
            p.error("--skin-ships needs --pack")
    if a.skin_name and not 1 <= len(a.skin_name) <= 32:
        p.error("--skin-name must be 1-32 characters")
    return a


def join_signed_values(argv):
    """argparse takes the value in `--nose -y` for an option of its own;
    rewrite it as `--nose=-y` (same for --up)."""
    out, i = [], 0
    while i < len(argv):
        if argv[i] in ("--nose", "--up") and i + 1 < len(argv) and argv[i + 1].startswith("-") \
                and argv[i + 1].lower() in ("-x", "-y", "-z"):
            out.append(f"{argv[i]}={argv[i + 1]}")
            i += 2
        else:
            out.append(argv[i])
            i += 1
    return out


# --- scene -----------------------------------------------------------------


def empty_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    return bpy.context.scene


def import_model(path):
    """Imports the model into the current scene; returns its mesh objects."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in IMPORT_EXT:
        fail(f"{path}: unsupported file type (use {' '.join(IMPORT_EXT)})")
    if not os.path.isfile(path):
        fail(f"{path}: no such file")
    before = set(bpy.data.objects)
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == ".obj":
        if hasattr(bpy.ops.wm, "obj_import"):
            bpy.ops.wm.obj_import(filepath=path)
        else:
            bpy.ops.import_scene.obj(filepath=path)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    elif ext == ".stl":
        if hasattr(bpy.ops.wm, "stl_import"):
            bpy.ops.wm.stl_import(filepath=path)
        else:
            bpy.ops.import_mesh.stl(filepath=path)
    elif ext == ".ply":
        if hasattr(bpy.ops.wm, "ply_import"):
            bpy.ops.wm.ply_import(filepath=path)
        else:
            bpy.ops.import_mesh.ply(filepath=path)
    elif ext == ".blend":
        with bpy.data.libraries.load(path, link=False) as (src, dst):
            dst.objects = list(src.objects)
        for ob in dst.objects:
            if ob is not None and ob.type in ("MESH", "EMPTY", "CURVE", "SURFACE", "META", "FONT"):
                bpy.context.scene.collection.objects.link(ob)
    new = [o for o in bpy.data.objects if o not in before]
    # Lights and cameras that came with the model would fight the kit's rig.
    for o in list(new):
        if o.type in ("LIGHT", "CAMERA"):
            bpy.data.objects.remove(o, do_unlink=True)
            new.remove(o)
    meshes = [o for o in new if o.type in ("MESH", "CURVE", "SURFACE", "META", "FONT")]
    if not meshes:
        fail(f"{path}: no meshes in the file")
    return new, meshes


def world_points(meshes):
    """Every vertex of the model in world space, as an (N, 3) array."""
    deps = bpy.context.evaluated_depsgraph_get()
    pts = []
    for ob in meshes:
        ev = ob.evaluated_get(deps)
        me = ev.to_mesh()
        n = len(me.vertices)
        if n:
            co = np.empty(n * 3, dtype=np.float64)
            me.vertices.foreach_get("co", co)
            co = co.reshape(n, 3)
            m = np.array(ev.matrix_world)
            pts.append(co @ m[:3, :3].T + m[:3, 3])
        ev.to_mesh_clear()
    if not pts:
        fail("the model has no vertices")
    return np.concatenate(pts)


AXES = {
    "+x": (1, 0, 0), "-x": (-1, 0, 0),
    "+y": (0, 1, 0), "-y": (0, -1, 0),
    "+z": (0, 0, 1), "-z": (0, 0, -1),
}


def rotation_to(src, dst):
    """3x3 rotation taking unit vector src onto dst."""
    q = mathutils.Vector(src).rotation_difference(mathutils.Vector(dst))
    return np.array(q.to_matrix())


def choose_up(pts, up):
    """Rotation that makes the model's up +Z."""
    if up != "auto":
        if up not in AXES:
            fail(f"--up {up}: use auto, +x, -x, +y, -y, +z or -z")
        return rotation_to(AXES[up], (0, 0, 1)), up
    ext = pts.max(0) - pts.min(0)
    if ext[2] > 1.3 * max(ext[0], ext[1]):
        # Much taller than long or wide: a model standing on its tail (as
        # text-to-3D tools often make them). Lay it down, top to the front.
        return rotation_to((0, 0, 1), (0, 1, 0)), "auto (laid down: it was standing up)"
    return np.eye(3), "auto (+z)"


def choose_nose(pts, nose):
    """Unit vector in the XY plane that the nose points along."""
    if nose != "auto":
        if nose not in ("+x", "-x", "+y", "-y"):
            fail(f"--nose {nose}: use auto, +y, -y, +x or -x")
        return np.array(AXES[nose][:2], dtype=np.float64), nose
    xy = pts[:, :2] - pts[:, :2].mean(0)
    cov = np.cov(xy.T) if len(xy) > 2 else np.eye(2)
    vals, vecs = np.linalg.eigh(cov)
    axis = vecs[:, 1]
    # Snap to a model axis when close: modellers line ships up with an axis.
    for cand in ((1, 0), (0, 1)):
        if abs(abs(axis @ np.array(cand)) - 1) < 0.02:
            axis = np.array(cand, dtype=np.float64)
    perp = np.array([-axis[1], axis[0]])
    t = xy @ axis
    s = xy @ perp
    lo, hi = t.min(), t.max()
    span = hi - lo
    front = t > hi - 0.2 * span
    back = t < lo + 0.2 * span
    def width(m):
        return np.ptp(s[m]) if m.sum() > 1 else 0.0
    wf, wb = width(front), width(back)
    sign = 1.0 if wf <= wb else -1.0
    ratio = math.sqrt(vals[1] / max(vals[0], 1e-12))
    how = f"auto (long axis {ratio:.2f}x the short one; narrower end taken as the nose)"
    if ratio < 1.1:
        how += " - the model is nearly round, so check the nose and use --nose if wrong"
    return axis * sign, how


def normalise(objs, meshes, args):
    """Parents the model under a 'spin' empty at the origin, centred, scaled
    to radius 1 and nose along +Y. Returns the spin empty."""
    pts = world_points(meshes)
    up_rot, up_how = choose_up(pts, args.up)
    pts = pts @ up_rot.T
    nose, nose_how = choose_nose(pts, args.nose)
    # Turn about the vertical only. (A shortest-arc rotation between opposite
    # vectors, as for a nose along -Y, may pick a tilted axis and stand the
    # ship on its edge.)
    yaw = np.array(mathutils.Matrix.Rotation(math.atan2(nose[0], nose[1]), 3, "Z"))
    turn = np.array(mathutils.Matrix.Rotation(math.radians(-args.turn), 3, "Z"))
    rot = turn @ yaw @ up_rot
    p = pts @ (turn @ yaw).T
    centre = (p.max(0) + p.min(0)) / 2
    p = p - centre
    tilted = args.tilt or args.bank or args.roll_sheet or args.camera == "perspective"
    radius = np.sqrt((p ** 2).sum(1)).max() if tilted else np.sqrt((p[:, :2] ** 2).sum(1)).max()
    if radius <= 0:
        fail("the model has no size")
    log(f"up: {up_how}")
    log(f"nose: {nose_how}")
    log(f"size: {np.ptp(p, 0).round(3).tolist()} (model units), turning radius {radius:.3f}")

    m4 = np.eye(4)
    m4[:3, :3] = rot / radius
    m4[:3, 3] = -centre / radius
    model = bpy.data.objects.new("shipkit_model", None)
    bpy.context.scene.collection.objects.link(model)
    model.matrix_world = mathutils.Matrix(m4.tolist())
    spin = bpy.data.objects.new("shipkit_spin", None)
    bpy.context.scene.collection.objects.link(spin)
    model.parent = spin
    for o in objs:
        if o.parent is None:
            # Keep the object's own placement, now relative to `model`, so
            # model's centring, scaling and turning apply on top of it.
            mw = o.matrix_world.copy()
            o.parent = model
            o.matrix_parent_inverse = mathutils.Matrix.Identity(4)
            o.matrix_basis = mw
    return spin


def set_engine(scene, args):
    r = scene.render
    if args.engine == "cycles":
        r.engine = "CYCLES"
        scene.cycles.samples = args.samples
        scene.cycles.device = "CPU"
        try:
            scene.cycles.use_denoising = True
        except AttributeError:
            pass
    elif args.engine == "eevee":
        for name in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"):
            try:
                r.engine = name
                break
            except TypeError:
                continue
        scene.eevee.taa_render_samples = args.samples
    else:
        r.engine = "BLENDER_WORKBENCH"
        scene.display.shading.light = "STUDIO"
        scene.display.shading.color_type = "MATERIAL"
    size = args.frame * args.supersample
    r.resolution_x = r.resolution_y = size
    r.resolution_percentage = 100
    r.film_transparent = True
    r.image_settings.file_format = "PNG"
    r.image_settings.color_mode = "RGBA"
    r.image_settings.color_depth = "8"
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    scene.view_settings.exposure = args.exposure


def add_camera(scene, args):
    cam = bpy.data.cameras.new("shipkit_camera")
    # The ship has radius 1 and spins about the centre, so a frame 2/fill
    # wide holds every turn with (1 - fill) to spare.
    half = 1.0 / args.fill
    if args.camera == "perspective":
        cam.type = "PERSP"
        cam.sensor_fit = "HORIZONTAL"
        cam.angle = math.radians(args.fov)
        # Far enough that a part 1 unit nearer the camera (a raised wing)
        # still fits: the frame is `half` wide at distance - 1.
        distance = 1.0 + half / math.tan(cam.angle / 2)
    else:
        cam.type = "ORTHO"
        cam.ortho_scale = 2.0 * half
        distance = 10.0
    cam.clip_start, cam.clip_end = 0.01, 1000.0
    ob = bpy.data.objects.new("shipkit_camera", cam)
    scene.collection.objects.link(ob)
    t = math.radians(args.tilt)
    # Straight down with screen-up = +Y; a tilt leans the camera back towards
    # the bottom of the screen, so you see a little of each ship's tail side.
    ob.location = (0.0, -distance * math.sin(t), distance * math.cos(t))
    ob.rotation_euler = (t, 0.0, 0.0)
    scene.camera = ob


def add_lights(scene, args):
    """Key, fill and rim suns. They are fixed in the world, and the camera
    never moves, so they are fixed to the screen: the light comes from the
    same side whichever way the ship faces, as on the classic ships."""
    rig = (
        # name, direction the light comes FROM (screen: +x right, +y up, +z
        # towards the viewer), strength, colour, softness (degrees)
        ("key", (-1.0, 1.0, 1.4), args.key, (1.0, 0.96, 0.9), 8),
        ("fill", (1.0, -0.7, 0.9), args.fill_light, (0.75, 0.85, 1.0), 25),
        ("rim", (1.0, 1.0, 0.25), args.rim, (1.0, 1.0, 1.0), 4),
    )
    for name, frm, strength, colour, soft in rig:
        if strength <= 0:
            continue
        light = bpy.data.lights.new(f"shipkit_{name}", "SUN")
        light.energy = strength
        light.color = colour
        light.angle = math.radians(soft)
        ob = bpy.data.objects.new(f"shipkit_{name}", light)
        scene.collection.objects.link(ob)
        ob.rotation_euler = mathutils.Vector(frm).normalized().to_track_quat("Z", "Y").to_euler()
    world = bpy.data.worlds.new("shipkit_world")
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    bg.inputs["Color"].default_value = (0.55, 0.6, 0.75, 1.0)
    bg.inputs["Strength"].default_value = args.ambient
    scene.world = world


# --- team tint ---------------------------------------------------------------


def _base_socket(mat):
    for node in mat.node_tree.nodes:
        if node.type == "BSDF_PRINCIPLED":
            return node.inputs["Base Color"]
    for node in mat.node_tree.nodes:
        if node.type == "BSDF_DIFFUSE":
            return node.inputs["Color"]
    return None


def _mix_sockets(node):
    fac = node.inputs["Factor"] if "Factor" in node.inputs else node.inputs[0]
    a = [s for s in node.inputs if s.name == "A" and s.type == "RGBA"][0]
    b = [s for s in node.inputs if s.name == "B" and s.type == "RGBA"][0]
    out = [s for s in node.outputs if s.type == "RGBA"][0]
    return fac, a, b, out


def setup_tint(meshes):
    """Puts a team-colour mix in front of the base colour of each material
    named 'tint' (whole material) and, for meshes with a colour attribute
    named 'tint', of their materials (masked by that attribute's red).
    Returns the list of (fac socket, colour socket, full factor) to drive."""
    targets = []
    has_mask = {}
    for ob in meshes:
        if ob.type == "MESH":
            names = {a.name.lower() for a in getattr(ob.data, "color_attributes", [])}
            names |= {a.name.lower() for a in ob.data.attributes}
            has_mask[ob.name] = TINT_KEY in names
    seen = set()
    for ob in meshes:
        for slot in ob.material_slots:
            mat = slot.material
            if mat is None or mat.name in seen:
                continue
            whole = TINT_KEY in mat.name.lower()
            masked = has_mask.get(ob.name, False)
            if not (whole or masked):
                continue
            seen.add(mat.name)
            mat.use_nodes = True
            base = _base_socket(mat)
            if base is None:
                log(f"material {mat.name}: no base colour to tint; skipped")
                continue
            nt = mat.node_tree
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            fac, a, b, out = _mix_sockets(mix)
            team = nt.nodes.new("ShaderNodeRGB")
            team.name = "shipkit_team"
            nt.links.new(team.outputs[0], b)
            if base.is_linked:
                # A textured surface: take the team hue, keep the texture's
                # light and dark so the detail survives.
                mix.blend_type = "COLOR"
                nt.links.new(base.links[0].from_socket, a)
            else:
                mix.blend_type = "MIX"
                a.default_value = base.default_value[:]
            nt.links.new(out, base)
            if masked and not whole:
                attr = nt.nodes.new("ShaderNodeAttribute")
                attr.attribute_name = TINT_KEY
                mask = nt.nodes.new("ShaderNodeMath")
                mask.operation = "MULTIPLY"
                nt.links.new(attr.outputs["Color"], mask.inputs[0])
                targets.append((mask.inputs[1], team.outputs[0], 1.0))
                nt.links.new(mask.outputs[0], fac)
            else:
                targets.append((fac, team.outputs[0], 1.0))
            log(f"tint: material {mat.name} ({'whole' if whole else 'masked'})")
    return targets


def apply_tint(targets, rgb):
    """rgb None: original colours; else an sRGB byte triple."""
    for fac, colour, full in targets:
        if rgb is None:
            fac.default_value = 0.0
        else:
            lin = ss.srgb_to_linear(np.array(rgb) / 255.0)
            colour.default_value = (*lin.tolist(), 1.0)
            fac.default_value = full


# --- rendering ---------------------------------------------------------------


def read_render(path):
    """A rendered 8-bit PNG as a float sRGB straight-alpha (H, W, 4) array."""
    img = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = img.size
        buf = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(buf)
    finally:
        bpy.data.images.remove(img)
    return buf.reshape(h, w, 4)[::-1].astype(np.float64)


def render_frames(scene, spin, args, roll_deg, workdir, tag):
    """The 40 headings at one roll angle (positive: right wing down), before
    palette and outline."""
    frames = []
    for n in range(ss.FRAMES):
        yaw = mathutils.Matrix.Rotation(-math.radians(ss.frame_degrees(n)), 4, "Z")
        roll = mathutils.Matrix.Rotation(math.radians(roll_deg), 4, "Y")
        spin.matrix_world = yaw @ roll
        path = os.path.join(workdir, f"{tag}-{n:02d}.png")
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        big = read_render(path)
        small = ss.downscale(big, args.supersample)
        frames.append(ss.finish_alpha(small, args.alpha, args.alpha_threshold))
    log(f"{tag}: 40 frames")
    return frames


def finish_frames(frames, args):
    """Palette (shared by every frame given, so the main and roll sheets of
    one ship use the same colours) and outline."""
    if args.palette:
        frames = ss.reduce_palette(frames, args.palette)
    if args.outline:
        rgb = ss.parse_colour(args.outline)
        frames = [ss.outline(f, rgb) for f in frames]
    return frames


# --- the test ship -------------------------------------------------------------


def _mat(name, rgb, metallic=0.0, rough=0.5, emit=None):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    p = m.node_tree.nodes["Principled BSDF"]
    p.inputs["Base Color"].default_value = (*rgb, 1.0)
    p.inputs["Metallic"].default_value = metallic
    p.inputs["Roughness"].default_value = rough
    if emit:
        key = "Emission Color" if "Emission Color" in p.inputs else "Emission"
        p.inputs[key].default_value = (*emit, 1.0)
        if "Emission Strength" in p.inputs:
            p.inputs["Emission Strength"].default_value = 4.0
    return m


def _plate(name, outline, z0, z1, mat):
    """A flat plate: an XY polygon extruded from z0 to z1."""
    n = len(outline)
    verts = [(x, y, z0) for x, y in outline] + [(x, y, z1) for x, y in outline]
    faces = [list(range(n))[::-1], list(range(n, 2 * n))]
    faces += [[i, (i + 1) % n, n + (i + 1) % n, n + i] for i in range(n)]
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    me.materials.append(mat)
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    bev = ob.modifiers.new("bevel", "BEVEL")
    bev.width, bev.segments = 0.03, 2
    return ob


def make_test_ship(path):
    """The kit's own test fighter, made from primitives here (no outside
    assets): a long hull, swept wings with 'tint' stripes, tail fins, a glass
    canopy and two glowing engines. Nose along +Y, up +Z, about 5 x 3.6."""
    empty_scene()
    hull = _mat("hull", (0.42, 0.45, 0.5), metallic=0.7, rough=0.35)
    trim = _mat("trim", (0.12, 0.13, 0.15), metallic=0.5, rough=0.5)
    tint = _mat("tint", (0.85, 0.85, 0.85), metallic=0.2, rough=0.4)
    glass = _mat("cockpit", (0.05, 0.12, 0.2), metallic=0.0, rough=0.08)
    glow = _mat("engine", (1.0, 0.45, 0.1), emit=(1.0, 0.45, 0.1))

    bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=12, radius=1.0)
    body = bpy.context.object
    body.name = "hull"
    body.scale = (0.48, 2.5, 0.34)
    body.location = (0, 0.1, 0)
    body.data.materials.append(hull)
    bpy.ops.object.shade_smooth()

    bpy.ops.mesh.primitive_uv_sphere_add(segments=16, ring_count=8, radius=1.0)
    canopy = bpy.context.object
    canopy.name = "cockpit"
    canopy.scale = (0.24, 0.62, 0.2)
    canopy.location = (0, 0.9, 0.22)
    canopy.data.materials.append(glass)
    bpy.ops.object.shade_smooth()

    for side in (1, -1):
        def mirror(pts):
            return [(side * x, y) for x, y in pts][:: side]
        _plate(f"wing{side}", mirror([(0.35, 0.4), (1.8, -1.05), (1.85, -1.5), (0.4, -1.25)]),
               -0.06, 0.06, hull)
        _plate(f"stripe{side}", mirror([(0.85, -0.05), (1.6, -0.88), (1.66, -1.2), (0.9, -0.62)]),
               0.06, 0.1, tint)
        fin = _plate(f"fin{side}", mirror([(0.3, -1.3), (0.38, -1.4), (0.38, -2.25), (0.3, -2.2)]),
                     0.0, 0.5, tint)
        fin.rotation_euler = (0, math.radians(-25 * side), 0)
        bpy.ops.mesh.primitive_cylinder_add(vertices=16, radius=0.17, depth=0.9)
        eng = bpy.context.object
        eng.name = f"engine{side}"
        eng.rotation_euler = (math.radians(90), 0, 0)
        eng.location = (0.5 * side, -1.75, 0)
        eng.data.materials.append(trim)
        bpy.ops.mesh.primitive_cylinder_add(vertices=16, radius=0.13, depth=0.06)
        g = bpy.context.object
        g.name = f"glow{side}"
        g.rotation_euler = (math.radians(90), 0, 0)
        g.location = (0.5 * side, -2.22, 0)
        g.data.materials.append(glow)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    bpy.ops.export_scene.gltf(filepath=path, export_format="GLB", export_apply=True)
    log(f"wrote the test ship: {path}")


# --- main ------------------------------------------------------------------------


def suggest_radius(frames):
    """Pixels from the frame centre to the farthest solid pixel, over all
    frames, and a radius for the zone that matches the visible hull."""
    h, w = frames[0].shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    d = np.sqrt((xx + 0.5 - w / 2) ** 2 + (yy + 0.5 - h / 2) ** 2)
    far = max(float(d[f[..., 3] > 0].max()) if (f[..., 3] > 0).any() else 0.0 for f in frames)
    return far, max(1, round(far * 0.8))


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    args = parse_args(argv)
    if args.make_test_ship:
        make_test_ship(args.make_test_ship)
        if not args.model:
            args.model = args.make_test_ship
    if args.prompt or args.image or args.resume:
        return from_prompt(args)
    render_model(args, os.path.abspath(args.model))


def from_prompt(args):
    """--prompt: get the model(s) from the service, then render. With
    --candidates, render each one (sheet and GIF) and a contact sheet of their
    nose-up frames, and stop there: run the kit again on the one you pick."""
    import shipprompt
    import providers
    import sprites
    name = (args.prompt or (os.path.splitext(os.path.basename(args.image))[0] if args.image
                            else f"{args.provider}-{args.resume}"))
    out = os.path.abspath(args.out or "".join(
        c if c.isalnum() else "-" for c in name.lower()).strip("-")[:40] + ".png")
    out_stem = os.path.splitext(out)[0]
    try:
        models = shipprompt.fetch(args.prompt, args.provider, args.candidates, out_stem,
                                  paid=args.paid, raw=args.raw_prompt, image=args.image,
                                  options=shipprompt.parse_options(args.provider_option), log=log,
                                  resume=args.resume)
    except (providers.ProviderError, ValueError, OSError) as e:
        fail(str(e))
    if len(models) == 1:
        args.out = out
        return render_model(args, os.path.abspath(models[0]))
    noses = []
    pack, args.pack = args.pack, None
    for path in models:
        args.out = os.path.splitext(path)[0] + ".png"
        noses.append(render_model(args, os.path.abspath(path))[0][2][0])
    contact = out_stem + "-candidates.png"
    ss.write_png(contact, sprites.contact_sheet(noses))
    log(f"wrote {contact}: the {len(models)} candidates, numbered from 1")
    log("look at their GIFs, then render the one you pick, for example:")
    again = f" --pack {pack}" if pack else " --pack <folder>"
    log(f"  blender -b --python shipkit.py -- --model {os.path.relpath(models[0])}"
        f" --out {os.path.relpath(out)}{again}")


def render_model(args, model):
    """Renders one model into its sheet(s), GIF and (with --pack) pack.
    Returns [(tag, path, frames, sheet, roll sheet), ...]."""
    stem = os.path.splitext(os.path.basename(model))[0]
    out = os.path.abspath(args.out or os.path.join(os.path.dirname(model), stem + ".png"))
    out_stem = os.path.splitext(out)[0]
    tints = []
    for t in args.tint:
        try:
            tints.append(ss.parse_tint(t))
        except ValueError as e:
            fail(str(e))

    scene = empty_scene()
    objs, meshes = import_model(model)
    log(f"imported {model}: {len(meshes)} mesh object(s)")
    spin = normalise(objs, meshes, args)
    set_engine(scene, args)
    add_camera(scene, args)
    add_lights(scene, args)
    targets = setup_tint(meshes)
    if tints and not targets:
        fail("--tint needs a material named 'tint' or a colour attribute named 'tint' "
             "(see README: Team colours)")

    variants = []  # (tag, tint rgb or None, output path stem)
    if not tints or not args.no_base:
        variants.append(("base", None, out_stem))
    for name, rgb in tints:
        variants.append((name, rgb, f"{out_stem}-{name}"))

    workdir = args.keep_renders or tempfile.mkdtemp(prefix="shipkit-")
    os.makedirs(workdir, exist_ok=True)
    written = []
    try:
        for tag, rgb, stem_path in variants:
            apply_tint(targets, rgb)
            frames = render_frames(scene, spin, args, args.bank, workdir, tag)
            rolls = []
            if args.roll_sheet:
                for deg in ss.ROLL_ANGLES:
                    side = "left" if deg < 0 else "right"
                    rolls += render_frames(scene, spin, args, deg, workdir,
                                           f"{tag}-roll-{side}{abs(deg)}")
            done = finish_frames(frames + rolls, args)
            frames, rolls = done[: ss.FRAMES], done[ss.FRAMES:]
            path = stem_path + ".png"
            if stem_path == out_stem:
                path = out
            sheet = ss.assemble(frames)
            roll_sheet = None
            ss.write_png(path, sheet)
            log(f"wrote {path} ({sheet.shape[1]}x{sheet.shape[0]}, 40 frames of {args.frame})")
            if rolls:
                roll_path = stem_path + "-roll.png"
                roll_sheet = ss.assemble_roll(
                    [rolls[i * ss.FRAMES:(i + 1) * ss.FRAMES] for i in range(len(ss.ROLL_ANGLES))])
                ss.write_png(roll_path, roll_sheet)
                log(f"wrote {roll_path} ({roll_sheet.shape[1]}x{roll_sheet.shape[0]}, "
                    f"10 rolls x 40 frames of {args.frame})")
            written.append((tag, path, frames, sheet, roll_sheet))
    finally:
        if not args.keep_renders:
            shutil.rmtree(workdir, ignore_errors=True)

    if not args.no_gif:
        gif = os.path.abspath(args.gif or out_stem + ".gif")
        ss.write_gif(gif, written[0][2], scale=max(1, 108 // args.frame))
        log(f"wrote {gif}")

    skin_ships = None
    if args.pack and args.skin_ships:
        skin_ships = ss.parse_ships(args.skin_ships)
    far, radius = suggest_radius(written[0][2])
    if args.pack and args.roll_sheet and args.frame > ss.ROLL_FRAME_MAX:
        log(f"note: the pack leaves the roll sheet out: a pack roll image needs frames of "
            f"{ss.ROLL_FRAME_MAX} px or less (spec page ship-visual)")
    log(f"the hull reaches {far:.1f} px from the frame centre; a zone Radius of about "
        f"{radius} matches it")

    if args.pack:
        pack_id = args.pack_id or "ships." + "".join(
            c if c.isalnum() else "-" for c in stem.lower()).strip("-")
        sheets = []
        for i, (tag, path, _, sheet, roll_sheet) in enumerate(written):
            fstem = "".join(c if c.isalnum() or c in "._-" else "-"
                            for c in os.path.splitext(os.path.basename(path))[0].lower())
            if args.frame > ss.ROLL_FRAME_MAX:
                roll_sheet = None
            extras = {}
            if skin_ships is not None:
                extras["skin_ships"] = skin_ships
                label = args.skin_name if tag == "base" else tag.replace("-", " ").title()
                if label:
                    extras["name"] = label[:32]
            sheets.append((args.sheet_id + i, fstem, sheet, roll_sheet, extras))
        import shipprompt
        try:
            ss.write_pack(args.pack, pack_id, sheets, name=args.pack_name,
                          version=args.pack_version,
                          description=args.pack_description or shipprompt.provenance(model),
                          authors=tuple(args.author) or ("Open SubSpace contributors",),
                          license_id=args.license)
        except ValueError as e:
            fail(str(e))
        log(f"wrote pack folder {os.path.abspath(args.pack)} ({pack_id})")
        for sid, fstem, _, roll_sheet, _ in sheets:
            roll = f" (roll: assets/ships/{fstem}-roll.png)" if roll_sheet is not None else ""
            log(f"  sheet {sid}: assets/ships/{fstem}.png{roll}")
        if skin_ships is not None:
            ships = " ".join(ss.SHIP_NAMES[s].title() for s in skin_ships)
            log(f"next: oss-pack pack {args.pack}   then in the zone's global.conf (skins module):")
            log(f"  [Skins]  Pack = {pack_id}")
            for sid, _, _, _, extras in sheets:
                log(f"  Skin{sid} = {ships}, {extras.get('name') or 'Skin ' + str(sid)}")
        else:
            log(f"next: oss-pack pack {args.pack}   then in arena.conf, for example:")
            log(f"  [ShipVisual]  JavelinSheet = {pack_id}:{args.sheet_id}   "
                f"JavelinRadius = {radius}")
        if shipprompt.provenance(model):
            log("the model came from a generation service: check its terms for your plan "
                "before a zone serves this pack")
    return written


if __name__ == "__main__":
    main()
