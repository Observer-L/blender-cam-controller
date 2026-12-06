"""Blender 5.3.0 white-box (白模) scene builder for the Japanese kitchen scene.

Includes:
- 01_Architecture: Room shell, window, balcony door, cupboard, balcony
- 02_Kitchen_Units: Range hood, upper/lower cabinets, sink, stove
- 03_Dining_Furniture: Dining table, 3 slatted chairs, pendant lamp
- 04_Props_Blockout: Kitchen countertop & windowsill props
- 05_Camera_And_Light: Main wide camera, dining close-up camera, afternoon sun
- 06_Characters: 2 seated white-box characters (man on left, woman behind table)
- 07_Cake_And_WineGlasses: Detailed birthday cake on plate + 2 red wine glasses

Run headless:
    /Applications/Blender.app/Contents/MacOS/Blender --background --python build_kitchen_scene.py
"""

import math
from pathlib import Path

import bmesh
import bpy
from mathutils import Euler, Matrix, Quaternion, Vector


OUTPUT_DIR = Path(__file__).resolve().parent
BLEND_PATH = OUTPUT_DIR / "japanese_kitchen_whitebox.blend"
PREVIEW_MAIN_PATH = OUTPUT_DIR / "preview_camera.png"
PREVIEW_CLOSEUP_PATH = OUTPUT_DIR / "preview_dining_closeup.png"
PREVIEW_BALCONY_PATH = OUTPUT_DIR / "preview_balcony.png"


def reset_scene():
    """Reset Blender to a clean empty scene."""
    bpy.ops.wm.read_factory_settings(use_empty=True)


def get_or_create_collection(name, parent=None):
    """Create and link a Blender collection."""
    col = bpy.data.collections.new(name)
    if parent is None:
        bpy.context.scene.collection.children.link(col)
    else:
        parent.children.link(col)
    return col


def make_clay_material(name, rgba, roughness=0.72, metallic=0.0, alpha=1.0):
    """Create a neutral clay or simple glass material compatible with Blender 5.3."""
    mat = bpy.data.materials.new(name=name)
    if mat.node_tree is None and hasattr(mat, "use_nodes"):
        mat.use_nodes = True

    mat.diffuse_color = (rgba[0], rgba[1], rgba[2], alpha)
    if mat.node_tree:
        nodes = mat.node_tree.nodes
        links = mat.node_tree.links
        nodes.clear()
        out = nodes.new("ShaderNodeOutputMaterial")
        out.location = (300, 0)
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        bsdf.location = (0, 0)
        bsdf.inputs["Base Color"].default_value = (rgba[0], rgba[1], rgba[2], 1.0)
        bsdf.inputs["Roughness"].default_value = roughness
        if "Metallic" in bsdf.inputs:
            bsdf.inputs["Metallic"].default_value = metallic
        if alpha < 1.0:
            if "Alpha" in bsdf.inputs:
                bsdf.inputs["Alpha"].default_value = alpha
            if "Transmission Weight" in bsdf.inputs:
                bsdf.inputs["Transmission Weight"].default_value = 0.88
            bsdf.inputs["Roughness"].default_value = 0.04
            if "IOR" in bsdf.inputs:
                bsdf.inputs["IOR"].default_value = 1.48
        links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat


def link_mesh_object(
    name,
    bm,
    collection,
    material=None,
    smooth=False,
    location=(0.0, 0.0, 0.0),
    rotation_deg=(0.0, 0.0, 0.0),
    subsurf_levels=0,
):
    """Finalize a BMesh into a scene object and link it to a collection."""
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(name + "_Mesh")
    bm.to_mesh(mesh)
    bm.free()

    if smooth:
        for poly in mesh.polygons:
            poly.use_smooth = True

    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    obj.rotation_euler = Euler(tuple(math.radians(a) for a in rotation_deg), "XYZ")
    if material is not None:
        obj.data.materials.append(material)
    if subsurf_levels > 0:
        sub = obj.modifiers.new("Subsurf", "SUBSURF")
        sub.levels = subsurf_levels
        sub.render_levels = max(subsurf_levels, 2)
    collection.objects.link(obj)
    return obj


def add_box(name, x0, x1, y0, y1, z0, z1, collection, material=None, bevel_width=0.0):
    """Create an axis-aligned box spanning [x0,x1] x [y0,y1] x [z0,z1]."""
    bm = bmesh.new()
    cx = 0.5 * (x0 + x1)
    cy = 0.5 * (y0 + y1)
    cz = 0.5 * (z0 + z1)
    sx = max(abs(x1 - x0), 1e-4)
    sy = max(abs(y1 - y0), 1e-4)
    sz = max(abs(z1 - z0), 1e-4)

    ret = bmesh.ops.create_cube(bm, size=1.0)
    scale_mat = Matrix.Diagonal((sx, sy, sz, 1.0))
    trans_mat = Matrix.Translation((cx, cy, cz))
    bmesh.ops.transform(bm, matrix=trans_mat @ scale_mat, verts=ret["verts"])

    if bevel_width > 0.0:
        bmesh.ops.bevel(
            bm,
            geom=bm.edges[:],
            offset=bevel_width,
            segments=2,
            affect="EDGES",
        )

    return link_mesh_object(name, bm, collection, material=material)


def add_local_box_to_bm(bm, x0, x1, y0, y1, z0, z1, bevel_width=0.0):
    """Append an axis-aligned box into an existing BMesh."""
    cx = 0.5 * (x0 + x1)
    cy = 0.5 * (y0 + y1)
    cz = 0.5 * (z0 + z1)
    sx = max(abs(x1 - x0), 1e-4)
    sy = max(abs(y1 - y0), 1e-4)
    sz = max(abs(z1 - z0), 1e-4)

    ret = bmesh.ops.create_cube(bm, size=1.0)
    scale_mat = Matrix.Diagonal((sx, sy, sz, 1.0))
    trans_mat = Matrix.Translation((cx, cy, cz))
    bmesh.ops.transform(bm, matrix=trans_mat @ scale_mat, verts=ret["verts"])

    if bevel_width > 0.0:
        edges = list({e for v in ret["verts"] for e in v.link_edges})
        bmesh.ops.bevel(bm, geom=edges, offset=bevel_width, segments=2, affect="EDGES")


def add_cylinder(name, center, radius, depth, collection, material=None, segments=24, rotation_deg=(0.0, 0.0, 0.0)):
    """Create a cylinder centered at `center` along local Z."""
    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=segments,
        radius1=radius,
        radius2=radius,
        depth=depth,
    )
    return link_mesh_object(
        name,
        bm,
        collection,
        material=material,
        smooth=True,
        location=center,
        rotation_deg=rotation_deg,
    )


def add_tapered_cylinder(name, center, r_bottom, r_top, depth, collection, material=None, segments=28, rotation_deg=(0.0, 0.0, 0.0)):
    """Create a tapered cylinder / pot / bottle centered at `center`."""
    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=segments,
        radius1=r_bottom,
        radius2=r_top,
        depth=depth,
    )
    return link_mesh_object(
        name,
        bm,
        collection,
        material=material,
        smooth=True,
        location=center,
        rotation_deg=rotation_deg,
    )


def add_lathe_object(name, profile_rz, center, collection, material=None, segments=48, smooth=True):
    """Build a watertight lathed surface of revolution from a list of (radius, z) points."""
    bm = bmesh.new()
    rings = []
    pole_start = None
    pole_end = None

    for idx, (r, z) in enumerate(profile_rz):
        if r <= 1e-6:
            v = bm.verts.new((0.0, 0.0, z))
            if idx == 0:
                pole_start = v
            else:
                pole_end = v
            rings.append([v])
        else:
            ring = []
            for s in range(segments):
                ang = (2.0 * math.pi * s) / segments
                ring.append(bm.verts.new((r * math.cos(ang), r * math.sin(ang), z)))
            rings.append(ring)

    for idx in range(len(rings) - 1):
        r0 = rings[idx]
        r1 = rings[idx + 1]
        if len(r0) == 1 and len(r1) > 1:
            v_pole = r0[0]
            for s in range(segments):
                s_next = (s + 1) % segments
                bm.faces.new((v_pole, r1[s_next], r1[s]))
        elif len(r0) > 1 and len(r1) == 1:
            v_pole = r1[0]
            for s in range(segments):
                s_next = (s + 1) % segments
                bm.faces.new((r0[s], r0[s_next], v_pole))
        elif len(r0) > 1 and len(r1) > 1:
            for s in range(segments):
                s_next = (s + 1) % segments
                bm.faces.new((r0[s], r0[s_next], r1[s_next], r1[s]))

    # Close open ends if first or last radius > 0
    if pole_start is None and len(rings[0]) > 2:
        bm.faces.new(list(reversed(rings[0])))
    if pole_end is None and len(rings[-1]) > 2:
        bm.faces.new(rings[-1])

    return link_mesh_object(name, bm, collection, material=material, smooth=smooth, location=center)


def add_ellipsoid_to_bm(bm, center, radii, transform_mat=None, u_segs=16, v_segs=12):
    """Append an ellipsoid centered at `center` (or oriented by `transform_mat`) into `bm`."""
    ret = bmesh.ops.create_uvsphere(bm, u_segments=u_segs, v_segments=v_segs, radius=1.0)
    scale = Matrix.Diagonal((radii[0], radii[1], radii[2], 1.0))
    if transform_mat is not None:
        mat = Matrix.Translation(center) @ transform_mat @ scale
    else:
        mat = Matrix.Translation(center) @ scale
    bmesh.ops.transform(bm, matrix=mat, verts=ret["verts"])
    return ret["verts"]


def add_continuous_limb(bm, joints_radii, segments=14):
    """Loft a single continuous smooth limb tube along [(pos, radius), ...] with rounded caps."""
    rings = []
    n = len(joints_radii)
    for idx, (pos, r) in enumerate(joints_radii):
        p = Vector(pos)
        if idx == 0:
            tangent = (Vector(joints_radii[1][0]) - p).normalized()
        elif idx == n - 1:
            tangent = (p - Vector(joints_radii[-2][0])).normalized()
        else:
            t_prev = (p - Vector(joints_radii[idx - 1][0])).normalized()
            t_next = (Vector(joints_radii[idx + 1][0])).normalized()
            tangent = (t_prev + t_next)
            tangent = tangent.normalized() if tangent.length > 1e-5 else t_next

        ref = Vector((0.0, 0.0, 1.0)) if abs(tangent.z) < 0.9 else Vector((1.0, 0.0, 0.0))
        u = tangent.cross(ref).normalized()
        v = tangent.cross(u).normalized()

        ring = []
        for s in range(segments):
            ang = (2.0 * math.pi * s) / segments
            pt = p + r * (math.cos(ang) * u + math.sin(ang) * v)
            ring.append(bm.verts.new(pt))
        rings.append((ring, p, tangent, r))

    for i in range(len(rings) - 1):
        r0 = rings[i][0]
        r1 = rings[i + 1][0]
        for s in range(segments):
            sn = (s + 1) % segments
            bm.faces.new((r0[s], r0[sn], r1[sn], r1[s]))

    # Rounded start & end caps
    r_start, p_start, t_start, rad_start = rings[0]
    v_start = bm.verts.new(p_start - t_start * (rad_start * 0.65))
    for s in range(segments):
        sn = (s + 1) % segments
        bm.faces.new((v_start, r_start[sn], r_start[s]))

    r_end, p_end, t_end, rad_end = rings[-1]
    v_end = bm.verts.new(p_end + t_end * (rad_end * 0.65))
    for s in range(segments):
        sn = (s + 1) % segments
        bm.faces.new((r_end[s], r_end[sn], v_end))


def add_lofted_rings_to_bm(bm, rings_spec, segments=20):
    """Loft elliptical cross-section rings into a closed smooth organic shell.

    Each item in `rings_spec` is `(center_vec, rx, ry, frame_mat3x3)`.
    """
    rings = []
    for center, rx, ry, frame in rings_spec:
        ring = []
        for s in range(segments):
            ang = (2.0 * math.pi * s) / segments
            local_pt = Vector((rx * math.cos(ang), ry * math.sin(ang), 0.0))
            world_pt = center + (frame @ local_pt)
            ring.append(bm.verts.new(world_pt))
        rings.append(ring)

    for i in range(len(rings) - 1):
        r0 = rings[i]
        r1 = rings[i + 1]
        for s in range(segments):
            sn = (s + 1) % segments
            bm.faces.new((r0[s], r0[sn], r1[sn], r1[s]))

    # Rounded bottom & top pole caps
    c_bot, _, _, f_bot = rings_spec[0]
    v_bot = bm.verts.new(c_bot - f_bot @ Vector((0.0, 0.0, 0.025)))
    for s in range(segments):
        sn = (s + 1) % segments
        bm.faces.new((v_bot, rings[0][sn], rings[0][s]))

    c_top, _, _, f_top = rings_spec[-1]
    v_top = bm.verts.new(c_top + f_top @ Vector((0.0, 0.0, 0.025)))
    for s in range(segments):
        sn = (s + 1) % segments
        bm.faces.new((rings[-1][s], rings[-1][sn], v_top))


def build_frame(right_dir, forward_dir):
    """Construct a 3x3 orthonormal basis where local +X = right_dir, +Y = forward_dir."""
    x_v = Vector(right_dir).normalized()
    y_v = Vector(forward_dir).normalized()
    z_v = x_v.cross(y_v).normalized()
    y_v = z_v.cross(x_v).normalized()
    return Matrix((x_v, y_v, z_v)).transposed()


def build_architecture(col, mats):
    """Build walls, openings, window, balcony door, cupboard, and exterior balcony."""
    clay_wall = mats["wall"]
    clay_trim = mats["trim"]
    clay_glass = mats["glass"]

    # Back wall (Y in [0.00, 0.18]) split around window and balcony door openings
    add_box("Wall_Back_Left", -1.65, -0.88, 0.00, 0.18, 0.00, 2.45, col, clay_wall)
    add_box("Wall_Back_UnderWindow", -0.88, 0.62, 0.00, 0.18, 0.00, 1.07, col, clay_wall)
    add_box("Wall_Back_AboveWindow", -0.88, 0.62, 0.00, 0.18, 2.00, 2.45, col, clay_wall)
    add_box("Wall_Back_PierBetween", 0.62, 0.76, 0.00, 0.18, 0.00, 2.45, col, clay_wall)
    add_box("Wall_Back_AboveDoor", 0.76, 1.42, 0.00, 0.18, 2.02, 2.45, col, clay_wall)
    add_box("Wall_Back_RightCorner", 1.42, 1.50, 0.00, 0.18, 0.00, 2.45, col, clay_wall)

    # Left, Right walls, Floor, Ceiling (front enclosure wall & right-wall nib removed)
    add_box("Wall_Left", -1.80, -1.65, -4.20, 0.18, 0.00, 2.45, col, clay_wall)
    add_box("Wall_Right", 1.50, 1.65, -4.20, 0.18, 0.00, 2.45, col, clay_wall)
    add_box("Floor_Main", -1.80, 1.65, -4.35, 0.18, -0.10, 0.00, col, clay_wall)
    add_box("Ceiling_Main", -1.80, 1.65, -4.35, 0.18, 2.45, 2.58, col, clay_wall)

    # Window assembly (X in [-0.88, 0.62], Z in [1.07, 2.00])
    add_box("Window_Sill", -0.91, 0.65, -0.04, 0.20, 1.06, 1.11, col, clay_trim, bevel_width=0.003)
    add_box("Window_Frame_Top", -0.90, 0.64, -0.01, 0.18, 1.96, 2.01, col, clay_trim)
    add_box("Window_Frame_Left", -0.90, -0.85, -0.01, 0.18, 1.11, 1.96, col, clay_trim)
    add_box("Window_Frame_Right", 0.59, 0.64, -0.01, 0.18, 1.11, 1.96, col, clay_trim)

    # Sliding sashes
    add_box("Window_Sash_L_Top", -0.85, -0.09, 0.04, 0.08, 1.92, 1.96, col, clay_trim)
    add_box("Window_Sash_L_Bot", -0.85, -0.09, 0.04, 0.08, 1.11, 1.15, col, clay_trim)
    add_box("Window_Sash_L_L", -0.85, -0.81, 0.04, 0.08, 1.15, 1.92, col, clay_trim)
    add_box("Window_Sash_L_R", -0.13, -0.09, 0.04, 0.08, 1.15, 1.92, col, clay_trim)
    glass_l = add_box("Window_Glass_L", -0.81, -0.13, 0.056, 0.064, 1.15, 1.92, col, clay_glass)
    glass_l.visible_shadow = False

    add_box("Window_Sash_R_Top", -0.15, 0.59, 0.09, 0.13, 1.92, 1.96, col, clay_trim)
    add_box("Window_Sash_R_Bot", -0.15, 0.59, 0.09, 0.13, 1.11, 1.15, col, clay_trim)
    add_box("Window_Sash_R_L", -0.15, -0.11, 0.09, 0.13, 1.15, 1.92, col, clay_trim)
    add_box("Window_Sash_R_R", 0.55, 0.59, 0.09, 0.13, 1.15, 1.92, col, clay_trim)
    glass_r = add_box("Window_Glass_R", -0.11, 0.55, 0.106, 0.114, 1.15, 1.92, col, clay_glass)
    glass_r.visible_shadow = False

    add_box("Window_LightBar", -0.44, 0.22, -0.08, -0.01, 1.96, 2.02, col, clay_wall, bevel_width=0.004)

    # Balcony door assembly (X in [0.76, 1.42], Z in [0.00, 2.02])
    add_box("Door_Frame_Top", 0.74, 1.44, -0.01, 0.18, 1.98, 2.04, col, clay_trim)
    add_box("Door_Frame_Left", 0.74, 0.79, -0.01, 0.18, 0.00, 1.98, col, clay_trim)
    add_box("Door_Frame_Right", 1.39, 1.44, -0.01, 0.18, 0.00, 1.98, col, clay_trim)

    add_box("Door_Leaf_Top", 0.79, 1.39, 0.04, 0.09, 1.88, 1.98, col, clay_trim)
    add_box("Door_Leaf_Bottom", 0.79, 1.39, 0.04, 0.09, 0.00, 0.36, col, clay_trim)
    add_box("Door_Leaf_Left", 0.79, 0.87, 0.04, 0.09, 0.36, 1.88, col, clay_trim)
    add_box("Door_Leaf_Right", 1.31, 1.39, 0.04, 0.09, 0.36, 1.88, col, clay_trim)
    glass_d = add_box("Door_Glass", 0.87, 1.31, 0.061, 0.069, 0.36, 1.88, col, clay_glass)
    glass_d.visible_shadow = False

    add_box("Door_Closer_Body", 1.08, 1.32, 0.00, 0.04, 1.88, 1.95, col, clay_wall)
    add_box("Door_Closer_Arm", 0.96, 1.14, 0.00, 0.02, 1.93, 1.97, col, clay_wall)
    add_box("Door_Handle_Base", 0.815, 0.845, 0.02, 0.04, 0.90, 1.00, col, clay_wall)
    add_box("Door_Handle_Lever", 0.825, 0.93, -0.02, 0.02, 0.94, 0.965, col, clay_wall)
    add_box("Wall_Vent_AboveDoor", 1.02, 1.24, -0.02, 0.00, 2.18, 2.38, col, clay_wall, bevel_width=0.004)

    # Right-wall built-in double cupboard
    add_box("Cupboard_Right_Frame_Top", 1.46, 1.50, -1.12, -0.33, 1.25, 1.29, col, clay_trim)
    add_box("Cupboard_Right_Frame_L", 1.46, 1.50, -0.37, -0.33, 0.00, 1.25, col, clay_trim)
    add_box("Cupboard_Right_Frame_R", 1.46, 1.50, -1.12, -1.08, 0.00, 1.25, col, clay_trim)
    add_box("Cupboard_Right_Door_Back", 1.47, 1.50, -0.722, -0.37, 0.02, 1.25, col, clay_trim)
    add_box("Cupboard_Right_Door_Front", 1.47, 1.50, -1.08, -0.728, 0.02, 1.25, col, clay_trim)
    add_box("Cupboard_Right_Handle_1", 1.445, 1.47, -0.695, -0.682, 0.78, 0.90, col, clay_wall)
    add_box("Cupboard_Right_Handle_2", 1.445, 1.47, -0.768, -0.755, 0.78, 0.90, col, clay_wall)

    add_box("Wall_Notes_Main", 1.49, 1.50, -1.24, -0.96, 1.48, 1.74, col, clay_wall)
    add_box("Wall_Notes_Side", 1.49, 1.50, -1.38, -1.27, 1.56, 1.72, col, clay_wall)

    # Complete full-width Japanese apartment exterior balcony (X in [-1.75, 1.65], Y in [0.18, 1.40])
    # Side walls span full height/depth; floor & parapet sit strictly between side walls (no coplanar Z-fighting)
    add_box("Balcony_SideWall_Left", -1.75, -1.63, 0.182, 1.40, -0.09, 2.45, col, clay_wall)
    add_box("Balcony_SideWall_Right", 1.53, 1.65, 0.182, 1.40, -0.09, 2.45, col, clay_wall)
    add_box("Balcony_Partition_Panel_R", 1.515, 1.53, 0.42, 1.16, 0.06, 2.05, col, clay_trim, bevel_width=0.003)

    add_box("Balcony_Floor", -1.63, 1.53, 0.185, 1.26, -0.09, -0.02, col, clay_wall)
    add_box("Balcony_DoorStep", 0.74, 1.44, 0.185, 0.46, -0.02, 0.00, col, clay_trim, bevel_width=0.002)
    add_box("Balcony_OuterCurb", -1.63, 1.53, 1.22, 1.26, -0.02, 0.02, col, clay_trim)

    # Full-width parapet wall & coping (inset 0.005m from outer face of side walls to avoid coplanar artifacts)
    add_box("Balcony_Parapet", -1.63, 1.53, 1.26, 1.395, -0.09, 0.90, col, clay_wall)
    add_box("Balcony_Parapet_Coping", -1.76, 1.66, 1.24, 1.42, 0.90, 0.94, col, clay_trim, bevel_width=0.003)

    # Full-width handrail system (top rail, mid rail, 5 vertical posts)
    add_box("Balcony_Handrail_Top", -1.70, 1.60, 1.30, 1.36, 1.10, 1.14, col, clay_trim, bevel_width=0.003)
    add_box("Balcony_Handrail_Mid", -1.70, 1.60, 1.315, 1.345, 1.00, 1.025, col, clay_trim)
    for idx, px in enumerate([-1.62, -0.82, -0.02, 0.76, 1.52], start=1):
        add_box(f"Balcony_Handrail_Post_{idx}", px - 0.02, px + 0.02, 1.31, 1.35, 0.94, 1.10, col, clay_trim)

    # Overhead balcony ceiling / soffit
    add_box("Balcony_Ceiling", -1.75, 1.65, 0.182, 1.42, 2.45, 2.58, col, clay_wall)
    add_box("Balcony_Ceiling_Fascia", -1.75, 1.65, 1.36, 1.42, 2.36, 2.45, col, clay_trim)

    # Balcony fixtures: drainpipe on right, outdoor AC condenser on left, ceiling-hung laundry pole
    add_cylinder("Balcony_Drainpipe", (1.47, 1.18, 1.21), 0.038, 2.46, col, clay_trim)
    add_box("Balcony_AC_Foot_L", -1.50, -1.42, 0.44, 0.74, -0.02, 0.04, col, clay_trim)
    add_box("Balcony_AC_Foot_R", -1.04, -0.96, 0.44, 0.74, -0.02, 0.04, col, clay_trim)
    add_box("Balcony_AC_Unit", -1.54, -0.92, 0.42, 0.76, 0.04, 0.58, col, clay_wall, bevel_width=0.005)
    add_cylinder("Balcony_AC_FanGrille", (-1.30, 0.765, 0.31), 0.17, 0.015, col, clay_trim, rotation_deg=(90.0, 0.0, 0.0))
    add_box("Balcony_AC_ConduitBox", -0.92, -0.87, 0.48, 0.64, 0.12, 0.36, col, clay_trim)

    add_box("Balcony_LaundryHanger_L", -1.36, -1.32, 1.06, 1.10, 2.04, 2.45, col, clay_trim)
    add_box("Balcony_LaundryHanger_R", 0.50, 0.54, 1.06, 1.10, 2.04, 2.45, col, clay_trim)
    add_cylinder("Balcony_LaundryPole", (-0.41, 1.08, 2.05), 0.014, 2.05, col, clay_trim, rotation_deg=(0.0, 90.0, 0.0))


def build_kitchen_units(col, mats):
    """Build range hood, upper cabinets, backsplash, lower cabinets, sink, faucet, and stove."""
    clay_wall = mats["wall"]
    clay_trim = mats["trim"]

    add_box("Hood_UpperBody", -1.65, -0.95, -0.58, 0.00, 2.15, 2.45, col, clay_trim)
    add_box("Hood_Canopy", -1.65, -0.95, -0.62, 0.00, 2.02, 2.15, col, clay_trim, bevel_width=0.004)
    add_box("Hood_IntakeLip", -1.65, -0.95, -0.62, -0.02, 1.98, 2.02, col, clay_wall)

    add_box("UpperCab_Carcass", -0.95, 0.73, -0.36, 0.00, 2.02, 2.45, col, clay_wall)
    door_width = (0.73 - (-0.95) - 3 * 0.005) / 4.0
    for i in range(4):
        dx0 = -0.95 + i * (door_width + 0.005)
        dx1 = dx0 + door_width
        add_box(f"UpperCab_Door_{i+1}", dx0, dx1, -0.385, -0.36, 2.02, 2.445, col, clay_wall, bevel_width=0.002)

    add_box("Backsplash_Back", -1.65, -0.78, -0.006, 0.00, 0.85, 1.42, col, clay_trim)
    add_box("Backsplash_Left", -1.65, -1.644, -0.62, 0.00, 0.85, 1.42, col, clay_trim)

    add_box("LowerCab_ToeKick", -1.65, 0.72, -0.55, 0.00, 0.00, 0.08, col, clay_trim)
    add_box("LowerCab_Body", -1.65, 0.72, -0.60, 0.00, 0.08, 0.82, col, clay_wall)

    add_box("Stove_ControlPanel", -1.60, -0.88, -0.618, -0.60, 0.65, 0.815, col, clay_trim, bevel_width=0.002)
    add_box("Stove_FishGrill_Door", -1.42, -1.04, -0.626, -0.618, 0.67, 0.79, col, clay_wall, bevel_width=0.002)
    add_box("Stove_FishGrill_Handle", -1.34, -1.12, -0.642, -0.626, 0.755, 0.775, col, clay_trim)

    add_box("LowerCab_Door_1", -1.60, -1.245, -0.618, -0.60, 0.085, 0.64, col, clay_wall, bevel_width=0.002)
    add_box("LowerCab_Door_2", -1.235, -0.88, -0.618, -0.60, 0.085, 0.64, col, clay_wall, bevel_width=0.002)

    lower_doors = [(-0.87, -0.45), (-0.44, -0.02), (-0.01, 0.35), (0.36, 0.71)]
    for idx, (lx0, lx1) in enumerate(lower_doors, start=3):
        add_box(f"LowerCab_TopStrip_{idx}", lx0, lx1, -0.618, -0.60, 0.65, 0.815, col, clay_wall, bevel_width=0.002)
        add_box(f"LowerCab_Door_{idx}", lx0, lx1, -0.618, -0.60, 0.085, 0.64, col, clay_wall, bevel_width=0.002)

    add_box("Countertop_Left", -1.65, 0.02, -0.625, 0.00, 0.82, 0.85, col, clay_trim, bevel_width=0.002)
    add_box("Countertop_Right", 0.60, 0.725, -0.625, 0.00, 0.82, 0.85, col, clay_trim, bevel_width=0.002)
    add_box("Countertop_SinkBack", 0.02, 0.60, -0.10, 0.00, 0.82, 0.85, col, clay_trim)
    add_box("Countertop_SinkFront", 0.02, 0.60, -0.625, -0.52, 0.82, 0.85, col, clay_trim)

    add_box("Sink_Bottom", 0.02, 0.60, -0.52, -0.10, 0.67, 0.685, col, clay_trim)
    add_box("Sink_Wall_L", 0.015, 0.025, -0.52, -0.10, 0.685, 0.85, col, clay_trim)
    add_box("Sink_Wall_R", 0.595, 0.605, -0.52, -0.10, 0.685, 0.85, col, clay_trim)
    add_box("Sink_Wall_B", 0.02, 0.60, -0.105, -0.095, 0.685, 0.85, col, clay_trim)
    add_box("Sink_Wall_F", 0.02, 0.60, -0.525, -0.515, 0.685, 0.85, col, clay_trim)

    add_cylinder("Faucet_Base", (0.28, -0.06, 0.865), 0.022, 0.03, col, clay_wall)
    add_cylinder("Faucet_Stem", (0.28, -0.06, 0.96), 0.012, 0.16, col, clay_wall)
    add_box("Faucet_SpoutArm", 0.27, 0.29, -0.17, -0.06, 1.03, 1.05, col, clay_wall, bevel_width=0.004)
    add_cylinder("Faucet_Nozzle", (0.28, -0.165, 1.005), 0.011, 0.05, col, clay_wall)
    add_box("Faucet_Lever", 0.29, 0.34, -0.07, -0.05, 0.88, 0.90, col, clay_wall)

    add_box("Stove_TopPlate", -1.56, -0.92, -0.56, -0.08, 0.85, 0.87, col, clay_trim, bevel_width=0.003)
    for idx, (bx, by) in enumerate([(-1.40, -0.34), (-1.22, -0.20), (-1.06, -0.36)], start=1):
        add_cylinder(f"Stove_BurnerBase_{idx}", (bx, by, 0.876), 0.055, 0.012, col, clay_wall)
        add_box(f"Stove_Grate_A_{idx}", bx - 0.085, bx + 0.085, by - 0.007, by + 0.007, 0.875, 0.892, col, clay_trim)
        add_box(f"Stove_Grate_B_{idx}", bx - 0.007, bx + 0.007, by - 0.085, by + 0.085, 0.875, 0.892, col, clay_trim)


def create_slatted_chair(name, location, yaw_deg, col, material):
    """Build a slatted-back dining chair (+Y = backrest side, -Y = front of seat)."""
    bm = bmesh.new()

    seat_w = 0.44
    seat_d = 0.43
    seat_z_bot = 0.405
    seat_z_top = 0.432
    hw = seat_w * 0.5
    hd = seat_d * 0.5

    add_local_box_to_bm(bm, -hw, hw, -hd, hd, seat_z_bot, seat_z_top, bevel_width=0.004)

    leg_t = 0.036
    leg_inset_x = hw - 0.032
    leg_inset_y = hd - 0.032
    for sx in (-1.0, 1.0):
        lx = sx * leg_inset_x
        add_local_box_to_bm(
            bm, lx - leg_t * 0.5, lx + leg_t * 0.5, -leg_inset_y - leg_t * 0.5, -leg_inset_y + leg_t * 0.5, 0.0, seat_z_bot, bevel_width=0.002
        )
        add_local_box_to_bm(
            bm, lx - leg_t * 0.5, lx + leg_t * 0.5, leg_inset_y - leg_t * 0.5, leg_inset_y + leg_t * 0.5, 0.0, 0.855, bevel_width=0.003
        )
        add_local_box_to_bm(bm, lx - 0.012, lx + 0.012, -leg_inset_y, leg_inset_y, seat_z_bot - 0.045, seat_z_bot)
        add_local_box_to_bm(bm, lx - 0.011, lx + 0.011, -leg_inset_y, leg_inset_y, 0.13, 0.155)

    add_local_box_to_bm(bm, -leg_inset_x, leg_inset_x, -leg_inset_y - 0.012, -leg_inset_y + 0.012, seat_z_bot - 0.045, seat_z_bot)
    add_local_box_to_bm(bm, -leg_inset_x, leg_inset_x, leg_inset_y - 0.012, leg_inset_y + 0.012, seat_z_bot - 0.045, seat_z_bot)
    add_local_box_to_bm(bm, -leg_inset_x, leg_inset_x, leg_inset_y - 0.013, leg_inset_y + 0.013, 0.46, 0.49, bevel_width=0.002)

    n_seg = 6
    x_span = leg_inset_x * 2.0
    for i in range(n_seg):
        t0 = i / n_seg
        t1 = (i + 1) / n_seg
        xa = -leg_inset_x + t0 * x_span
        xb = -leg_inset_x + t1 * x_span
        t_mid = 0.5 * (t0 + t1)
        arch = 0.016 * (1.0 - (2.0 * t_mid - 1.0) ** 2)
        add_local_box_to_bm(
            bm, xa - 0.002, xb + 0.002, leg_inset_y - 0.016, leg_inset_y + 0.016, 0.815 + arch, 0.865 + arch, bevel_width=0.003
        )

    num_slats = 7
    slat_span = 0.30
    for k in range(num_slats):
        frac = k / (num_slats - 1) - 0.5
        sx = frac * slat_span
        add_local_box_to_bm(
            bm, sx - 0.011, sx + 0.011, leg_inset_y - 0.008, leg_inset_y + 0.008, 0.485, 0.83, bevel_width=0.0015
        )

    return link_mesh_object(name, bm, col, material=material, location=location, rotation_deg=(0.0, 0.0, yaw_deg))


def build_dining_furniture(col, mats):
    """Build dining table, 3 slatted chairs, and ceiling pendant lamp."""
    clay_trim = mats["trim"]
    clay_wall = mats["wall"]

    add_box("DiningTable_Top", -0.80, 0.68, -2.30, -1.42, 0.688, 0.72, col, clay_trim, bevel_width=0.005)
    leg_positions = [(-0.74, -2.24), (0.565, -2.24), (-0.74, -1.535), (0.565, -1.535)]
    for idx, (lx, ly) in enumerate(leg_positions, start=1):
        add_box(f"DiningTable_Leg_{idx}", lx, lx + 0.055, ly, ly + 0.055, 0.0, 0.688, col, clay_trim, bevel_width=0.002)

    add_box("DiningTable_Apron_Front", -0.685, 0.565, -2.228, -2.200, 0.62, 0.688, col, clay_trim)
    add_box("DiningTable_Apron_Back", -0.685, 0.565, -1.525, -1.497, 0.62, 0.688, col, clay_trim)
    add_box("DiningTable_Apron_Left", -0.728, -0.700, -2.185, -1.535, 0.62, 0.688, col, clay_trim)
    add_box("DiningTable_Apron_Right", 0.580, 0.608, -2.185, -1.535, 0.62, 0.688, col, clay_trim)

    # Chairs positioned to seat the two characters naturally (woman moved closer to man)
    create_slatted_chair("Chair_Center_Back", (-0.14, -1.26, 0.0), 0.0, col, clay_trim)
    create_slatted_chair("Chair_Left_Mid", (-0.98, -1.86, 0.0), 104.0, col, clay_trim)
    create_slatted_chair("Chair_Left_Front", (-0.64, -2.58, 0.0), 146.0, col, clay_trim)

    add_tapered_cylinder("PendantLamp_Shade", (-0.04, -2.12, 1.98), 0.27, 0.15, 0.11, col, clay_wall)
    add_cylinder("PendantLamp_Cord", (-0.04, -2.12, 2.24), 0.006, 0.42, col, clay_wall)
    add_cylinder("PendantLamp_PullChain", (0.04, -2.04, 1.81), 0.0025, 0.30, col, clay_wall)
    add_cylinder("PendantLamp_PullBead", (0.04, -2.04, 1.66), 0.009, 0.022, col, clay_trim)


def build_props_blockout(col, mats):
    """Build minimalist white-box prop placeholders."""
    clay_wall = mats["wall"]
    clay_trim = mats["trim"]

    add_cylinder("WallRack_Bar", (-1.62, -0.32, 1.86), 0.006, 0.52, col, clay_trim, rotation_deg=(90.0, 0.0, 0.0))
    add_cylinder("WallRack_Pan_1", (-1.60, -0.45, 1.62), 0.11, 0.04, col, clay_trim, rotation_deg=(0.0, 90.0, 0.0))
    add_cylinder("WallRack_Pan_2", (-1.59, -0.22, 1.54), 0.12, 0.045, col, clay_trim, rotation_deg=(0.0, 90.0, 0.0))
    add_box("WallRack_Spatula", -1.61, -1.60, -0.35, -0.31, 1.48, 1.82, col, clay_wall)

    add_cylinder("Stove_Pot_1", (-1.40, -0.34, 0.955), 0.095, 0.13, col, clay_wall)
    add_cylinder("Stove_Pot_1_Lid", (-1.40, -0.34, 1.025), 0.098, 0.015, col, clay_trim)
    add_cylinder("Stove_Pot_2", (-1.22, -0.20, 0.945), 0.085, 0.11, col, clay_wall)
    add_cylinder("Stove_FryPan", (-1.06, -0.36, 0.915), 0.105, 0.045, col, clay_trim)
    add_box("Stove_FryPan_Handle", -1.07, -1.05, -0.58, -0.46, 0.92, 0.935, col, clay_trim)

    add_cylinder("Sill_SteamerPot_Base", (-0.72, 0.08, 1.20), 0.105, 0.18, col, clay_wall)
    add_tapered_cylinder("Sill_SteamerPot_Top", (-0.72, 0.08, 1.335), 0.095, 0.065, 0.09, col, clay_trim)
    add_box("Sill_Books_1", -0.55, -0.52, 0.02, 0.16, 1.11, 1.32, col, clay_trim)
    add_box("Sill_Books_2", -0.515, -0.49, 0.02, 0.16, 1.11, 1.30, col, clay_wall)
    add_box("Sill_Board", -0.485, -0.465, 0.03, 0.17, 1.11, 1.37, col, clay_trim)

    for idx, (bx, r, h) in enumerate(
        [(-0.08, 0.025, 0.13), (-0.01, 0.030, 0.21), (0.06, 0.030, 0.22), (0.14, 0.036, 0.15)],
        start=1,
    ):
        add_cylinder(f"Sill_Bottle_{idx}", (bx, 0.08, 1.11 + h * 0.5), r, h, col, clay_wall)

    add_cylinder("Sill_Canister", (0.28, 0.08, 1.21), 0.055, 0.20, col, clay_trim)
    add_box("Sill_TissueBox", 0.42, 0.54, 0.03, 0.14, 1.11, 1.19, col, clay_wall, bevel_width=0.003)

    add_cylinder("Counter_Bottle_1", (-0.76, -0.22, 0.92), 0.026, 0.14, col, clay_trim)
    add_cylinder("Counter_Bottle_2", (-0.68, -0.20, 0.91), 0.028, 0.12, col, clay_wall)
    add_cylinder("Counter_Jar_White", (-0.34, -0.25, 0.92), 0.038, 0.14, col, clay_wall)

    add_box("Counter_DishRack_Tray", -0.28, 0.00, -0.46, -0.18, 0.85, 0.92, col, clay_wall, bevel_width=0.003)
    add_box("Counter_CuttingBoard", -0.20, -0.02, -0.17, -0.15, 0.85, 1.07, col, clay_wall, bevel_width=0.003)
    add_cylinder("Counter_SoapBottle", (0.52, -0.22, 0.915), 0.032, 0.13, col, clay_wall)

    bm_towel = bmesh.new()
    add_local_box_to_bm(bm_towel, 0.635, 0.675, -0.14, -0.02, 1.20, 1.88, bevel_width=0.004)
    link_mesh_object("Wall_Hanging_Towel", bm_towel, col, material=clay_wall, smooth=True)


def build_characters(col, mats):
    """Build 2 seated white-box clay figures matching reference Image 1."""
    clay_body = mats["wall"]
    clay_hair = mats["accent"]

    # ------------------------------------------------------------------
    # 1) Character_Man_Left: Seated on Chair_Left_Mid, leaning slightly
    #    forward toward the table with forearms resting on left tabletop
    #    & head pitched down at a 3/4 angle toward the cake.
    # ------------------------------------------------------------------
    bm_man = bmesh.new()
    man_fwd = Vector((0.97, 0.24, 0.0)).normalized()
    man_right = Vector((0.24, -0.97, 0.0)).normalized()
    man_frame = build_frame(man_right, man_fwd)

    # Continuous torso -> neck loft (no segmented seam at neck)
    man_torso_rings = [
        (Vector((-0.94, -1.86, 0.48)), 0.160, 0.120, man_frame),
        (Vector((-0.90, -1.85, 0.65)), 0.150, 0.112, man_frame),
        (Vector((-0.85, -1.84, 0.83)), 0.190, 0.130, man_frame),
        (Vector((-0.81, -1.83, 0.98)), 0.205, 0.115, man_frame),
        (Vector((-0.79, -1.83, 1.04)), 0.064, 0.060, man_frame),
        (Vector((-0.76, -1.825, 1.13)), 0.052, 0.050, man_frame),
    ]
    add_lofted_rings_to_bm(bm_man, man_torso_rings, segments=20)

    # Continuous legs (thighs below Z=0.58 to clear table apron at Z=0.62)
    for side in (-1.0, 1.0):
        hip = Vector((-0.93, -1.86, 0.49)) + side * 0.095 * man_right
        knee = hip + 0.34 * man_fwd + Vector((0.0, 0.0, -0.01))
        ankle = knee + 0.04 * man_fwd + Vector((0.0, 0.0, -0.42))
        foot_toe = ankle + 0.17 * man_fwd + Vector((0.0, 0.0, -0.02))
        add_continuous_limb(
            bm_man,
            [
                (hip, 0.068),
                (hip.lerp(knee, 0.5), 0.060),
                (knee, 0.054),
                (knee.lerp(ankle, 0.5), 0.047),
                (ankle, 0.038),
                (foot_toe, 0.032),
            ],
        )

    # Head pitched down and turned 3/4 toward cake/camera
    head_center = Vector((-0.73, -1.82, 1.21))
    head_rot = Euler((math.radians(-8.0), math.radians(22.0), math.radians(-26.0)), "XYZ").to_matrix().to_4x4()
    add_ellipsoid_to_bm(bm_man, head_center, (0.096, 0.086, 0.115), transform_mat=head_rot, u_segs=18, v_segs=14)
    nose_pos = head_center + head_rot.to_3x3() @ Vector((0.092, -0.005, -0.015))
    add_ellipsoid_to_bm(bm_man, nose_pos, (0.020, 0.013, 0.022), transform_mat=head_rot, u_segs=10, v_segs=8)

    # Continuous arms resting cleanly on tabletop (Z >= 0.72)
    l_sh = Vector((-0.85, -1.65, 0.94))
    l_up_mid = Vector((-0.82, -1.64, 0.85))
    l_elbow = Vector((-0.78, -1.66, 0.77))
    l_fore_mid = Vector((-0.69, -1.73, 0.755))
    l_wrist = Vector((-0.61, -1.79, 0.745))
    l_hand = Vector((-0.55, -1.83, 0.738))
    add_continuous_limb(
        bm_man,
        [(l_sh, 0.062), (l_up_mid, 0.054), (l_elbow, 0.046), (l_fore_mid, 0.040), (l_wrist, 0.031), (l_hand, 0.026)],
    )

    r_sh = Vector((-0.78, -2.00, 0.94))
    r_up_mid = Vector((-0.77, -2.02, 0.85))
    r_elbow = Vector((-0.75, -2.02, 0.77))
    r_fore_mid = Vector((-0.67, -1.95, 0.755))
    r_wrist = Vector((-0.59, -1.89, 0.745))
    r_hand = Vector((-0.53, -1.85, 0.738))
    add_continuous_limb(
        bm_man,
        [(r_sh, 0.062), (r_up_mid, 0.054), (r_elbow, 0.046), (r_fore_mid, 0.040), (r_wrist, 0.031), (r_hand, 0.026)],
    )

    link_mesh_object("Character_Man_Left", bm_man, col, material=clay_body, smooth=True, subsurf_levels=1)

    # Man's short hair cap
    bm_man_hair = bmesh.new()
    hair_pos = head_center + head_rot.to_3x3() @ Vector((-0.012, 0.0, 0.030))
    add_ellipsoid_to_bm(bm_man_hair, hair_pos, (0.100, 0.090, 0.094), transform_mat=head_rot, u_segs=18, v_segs=12)
    link_mesh_object("Character_Man_Hair", bm_man_hair, col, material=clay_hair, smooth=True, subsurf_levels=1)

    # ------------------------------------------------------------------
    # 2) Character_Woman_Back: Seated upright on Chair_Center_Back,
    #    moved closer to the man (woman_x = -0.14), facing camera (-Y).
    # ------------------------------------------------------------------
    bm_woman = bmesh.new()
    woman_x = -0.14
    woman_fwd = Vector((0.0, -1.0, 0.0))
    woman_right = Vector((-1.0, 0.0, 0.0))
    woman_frame = build_frame(woman_right, woman_fwd)

    # Continuous torso -> neck loft
    woman_torso_rings = [
        (Vector((woman_x, -1.25, 0.48)), 0.142, 0.108, woman_frame),
        (Vector((woman_x, -1.26, 0.64)), 0.120, 0.090, woman_frame),
        (Vector((woman_x, -1.27, 0.81)), 0.148, 0.104, woman_frame),
        (Vector((woman_x, -1.26, 0.94)), 0.168, 0.092, woman_frame),
        (Vector((woman_x, -1.26, 0.99)), 0.052, 0.048, woman_frame),
        (Vector((woman_x, -1.268, 1.08)), 0.042, 0.040, woman_frame),
    ]
    add_lofted_rings_to_bm(bm_woman, woman_torso_rings, segments=20)

    # Continuous legs under table
    for side in (-1.0, 1.0):
        hip = Vector((woman_x, -1.25, 0.48)) + side * 0.080 * woman_right
        knee = hip + Vector((0.0, -0.32, -0.01))
        ankle = knee + Vector((0.0, -0.03, -0.41))
        foot_toe = ankle + Vector((0.0, -0.15, -0.02))
        add_continuous_limb(
            bm_woman,
            [(hip, 0.058), (hip.lerp(knee, 0.5), 0.052), (knee, 0.046), (ankle, 0.034), (foot_toe, 0.028)],
        )

    # Head facing camera with gentle tilt
    w_head_center = Vector((woman_x, -1.275, 1.165))
    w_head_rot = Euler((math.radians(3.0), math.radians(2.0), math.radians(4.0)), "XYZ").to_matrix().to_4x4()
    add_ellipsoid_to_bm(bm_woman, w_head_center, (0.076, 0.086, 0.104), transform_mat=w_head_rot, u_segs=18, v_segs=14)
    w_nose_pos = w_head_center + w_head_rot.to_3x3() @ Vector((0.0, -0.086, -0.012))
    add_ellipsoid_to_bm(bm_woman, w_nose_pos, (0.011, 0.016, 0.016), transform_mat=w_head_rot, u_segs=10, v_segs=8)

    # Continuous relaxed arms behind tabletop (Y > -1.38)
    for sx, dx_sh, dx_elb, dx_hand in [(-1.0, -0.15, -0.18, -0.11), (1.0, 0.15, 0.18, 0.11)]:
        sh = Vector((woman_x + dx_sh, -1.26, 0.91))
        up_mid = Vector((woman_x + dx_sh + sx * 0.02, -1.265, 0.82))
        elb = Vector((woman_x + dx_elb, -1.275, 0.72))
        fore_mid = Vector((woman_x + 0.5 * (dx_elb + dx_hand), -1.31, 0.63))
        hand = Vector((woman_x + dx_hand, -1.35, 0.54))
        add_continuous_limb(
            bm_woman,
            [(sh, 0.050), (up_mid, 0.044), (elb, 0.038), (fore_mid, 0.032), (hand, 0.024)],
        )

    link_mesh_object("Character_Woman_Back", bm_woman, col, material=clay_body, smooth=True, subsurf_levels=1)

    # Woman's smooth hair cap, forehead bangs, cheek side-locks & rear bun
    bm_woman_hair = bmesh.new()
    w_hair_cap = w_head_center + w_head_rot.to_3x3() @ Vector((0.0, 0.010, 0.022))
    add_ellipsoid_to_bm(bm_woman_hair, w_hair_cap, (0.082, 0.090, 0.094), transform_mat=w_head_rot, u_segs=18, v_segs=12)
    w_bangs = w_head_center + w_head_rot.to_3x3() @ Vector((0.0, -0.054, 0.048))
    add_ellipsoid_to_bm(bm_woman_hair, w_bangs, (0.068, 0.034, 0.040), transform_mat=w_head_rot, u_segs=14, v_segs=10)
    for sx in (-1.0, 1.0):
        side_lock = w_head_center + w_head_rot.to_3x3() @ Vector((sx * 0.070, -0.020, -0.008))
        add_ellipsoid_to_bm(bm_woman_hair, side_lock, (0.018, 0.032, 0.062), transform_mat=w_head_rot, u_segs=10, v_segs=8)
    w_bun = w_head_center + w_head_rot.to_3x3() @ Vector((0.0, 0.096, -0.020))
    add_ellipsoid_to_bm(bm_woman_hair, w_bun, (0.045, 0.038, 0.048), transform_mat=w_head_rot, u_segs=12, v_segs=10)
    link_mesh_object("Character_Woman_Hair", bm_woman_hair, col, material=clay_hair, smooth=True, subsurf_levels=1)


def create_cream_swirl(name, center, col, material):
    """Build a fluted/spiraled piped whipped-cream rosette."""
    bm = bmesh.new()
    n_rings = 10
    n_seg = 24
    height = 0.032
    base_r = 0.0185
    rings = []

    for i in range(n_rings):
        t = i / (n_rings - 1)
        z = t * height
        r_env = base_r * ((1.0 - 0.88 * t) ** 0.85)
        if i == n_rings - 1:
            v_tip = bm.verts.new((0.0, 0.0, height + 0.002))
            rings.append([v_tip])
        else:
            ring = []
            for s in range(n_seg):
                theta = (2.0 * math.pi * s) / n_seg
                flute = 1.0 + 0.22 * math.cos(6.0 * theta + 4.5 * t)
                r = r_env * flute
                ring.append(bm.verts.new((r * math.cos(theta), r * math.sin(theta), z)))
            rings.append(ring)

    for i in range(len(rings) - 1):
        r0 = rings[i]
        r1 = rings[i + 1]
        if len(r1) == 1:
            v_tip = r1[0]
            for s in range(n_seg):
                sn = (s + 1) % n_seg
                bm.faces.new((r0[s], r0[sn], v_tip))
        else:
            for s in range(n_seg):
                sn = (s + 1) % n_seg
                bm.faces.new((r0[s], r0[sn], r1[sn], r1[s]))

    bm.faces.new(list(reversed(rings[0])))
    return link_mesh_object(name, bm, col, material=material, smooth=True, location=center)


def create_wine_glass(name, location, col, mats):
    """Build a lathed tulip red-wine glass with inner wine volume resting at `location`."""
    clay_glass = mats["glass"]
    clay_wine = mats["accent"]

    # Outer + inner profile (hollow tulip bowl, solid stem & foot)
    glass_profile = [
        (0.000, 0.000),
        (0.036, 0.000),
        (0.036, 0.003),
        (0.012, 0.007),
        (0.005, 0.012),
        (0.0042, 0.086),
        (0.010, 0.094),
        (0.029, 0.106),
        (0.038, 0.126),
        (0.036, 0.156),
        (0.031, 0.195),
        (0.029, 0.195),
        (0.034, 0.156),
        (0.0358, 0.126),
        (0.027, 0.108),
        (0.010, 0.098),
        (0.000, 0.097),
    ]
    glass_obj = add_lathe_object(name, glass_profile, location, col, material=clay_glass, segments=44, smooth=True)
    glass_obj.visible_shadow = False

    # Wine liquid filling the lower ~38% of the bowl
    wine_profile = [
        (0.000, 0.098),
        (0.010, 0.099),
        (0.0265, 0.109),
        (0.0348, 0.126),
        (0.0342, 0.135),
        (0.000, 0.135),
    ]
    wine_obj = add_lathe_object(f"{name}_WineLiquid", wine_profile, location, col, material=clay_wine, segments=40, smooth=True)
    wine_obj.visible_shadow = False


def create_cola_can(name, location, col, mats):
    """Build a 330ml canned cola white-box model with tapered neck, rolled rim, and pull tab."""
    clay_can = mats["trim"]
    clay_tab = mats["accent"]

    # Standard 330ml aluminum beverage can profile (height 0.122m, body radius 0.033m)
    can_profile = [
        (0.000, 0.004),
        (0.022, 0.003),
        (0.026, 0.000),
        (0.029, 0.004),
        (0.033, 0.014),
        (0.033, 0.103),
        (0.029, 0.114),
        (0.0268, 0.118),
        (0.0282, 0.1205),
        (0.0272, 0.122),
        (0.0255, 0.121),
        (0.0245, 0.1185),
        (0.000, 0.1185),
    ]
    add_lathe_object(name, can_profile, location, col, material=clay_can, segments=44, smooth=True)

    # Pull-tab and center rivet on the recessed top lid
    bm_tab = bmesh.new()
    # Center rivet
    ret_riv = bmesh.ops.create_cone(
        bm_tab, cap_ends=True, cap_tris=False, segments=16, radius1=0.0022, radius2=0.0022, depth=0.0018
    )
    bmesh.ops.transform(bm_tab, matrix=Matrix.Translation((0.0, 0.0, 0.0009)), verts=ret_riv["verts"])
    # Pull-tab body (rounded flat oval strip)
    add_local_box_to_bm(bm_tab, -0.007, 0.007, -0.004, 0.017, 0.0008, 0.0024, bevel_width=0.0005)
    link_mesh_object(
        f"{name}_PullTab",
        bm_tab,
        col,
        material=clay_tab,
        smooth=True,
        location=(location[0], location[1], location[2] + 0.1186),
        rotation_deg=(0.0, 0.0, -25.0),
    )


def build_cake_and_wineglasses(col, mats):
    """Build the birthday cake assembly on its plate and 2 red wine glasses on the table."""
    clay_white = mats["wall"]
    clay_trim = mats["trim"]
    clay_accent = mats["accent"]

    table_top_z = 0.72
    cake_xy = (-0.02, -1.86)
    cake_base = (cake_xy[0], cake_xy[1], table_top_z)

    # Ceramic plate
    plate_profile = [
        (0.000, 0.000),
        (0.105, 0.000),
        (0.122, 0.005),
        (0.155, 0.016),
        (0.168, 0.022),
        (0.165, 0.025),
        (0.120, 0.011),
        (0.104, 0.008),
        (0.000, 0.008),
    ]
    add_lathe_object("Cake_Plate", plate_profile, cake_base, col, material=clay_trim, segments=56, smooth=True)

    # Round sponge/cream cake body resting inside plate (clean minimalist white-box cake)
    cake_profile = [
        (0.000, 0.008),
        (0.109, 0.008),
        (0.113, 0.013),
        (0.113, 0.075),
        (0.109, 0.081),
        (0.103, 0.083),
        (0.000, 0.083),
    ]
    add_lathe_object("Cake_Body", cake_profile, cake_base, col, material=clay_white, segments=56, smooth=True)

    # 2 Red Wine Glasses flanking the cake
    create_wine_glass("WineGlass_Left", (-0.42, -1.68, table_top_z), col, mats)
    create_wine_glass("WineGlass_Right", (0.36, -1.88, table_top_z), col, mats)

    # Canned cola on the dining table (right-back of the cake, left of right wine glass)
    create_cola_can("Cola_Can", (0.22, -1.64, table_top_z), col, mats)


def setup_camera_and_lighting(col):
    """Create wide room camera, dining close-up camera, afternoon sun, and soft clay world."""
    scene = bpy.context.scene

    world = bpy.data.worlds.new("Whitebox_World")
    if world.node_tree is None and hasattr(world, "use_nodes"):
        world.use_nodes = True
    if world.node_tree:
        bg = world.node_tree.nodes.get("Background")
        if bg:
            bg.inputs["Color"].default_value = (0.76, 0.80, 0.86, 1.0)
            bg.inputs["Strength"].default_value = 0.45
    scene.world = world

    # 1) Camera_Main: full room 21.5mm perspective (default active camera)
    cam_data = bpy.data.cameras.new("Camera_Main_Data")
    cam_data.lens = 21.5
    cam_data.sensor_width = 36.0
    cam_data.clip_start = 0.05
    cam_data.clip_end = 100.0

    cam_pos = Vector((-0.03, -3.45, 1.24))
    cam_target = Vector((-0.05, 0.0, 1.09))
    cam_obj = bpy.data.objects.new("Camera_Main", cam_data)
    cam_obj.location = cam_pos
    cam_obj.rotation_euler = (cam_target - cam_pos).normalized().to_track_quat("-Z", "Y").to_euler()
    col.objects.link(cam_obj)

    # 2) Camera_Closeup_Dining: medium two-shot matching reference Image 1
    cu_data = bpy.data.cameras.new("Camera_Closeup_Dining_Data")
    cu_data.lens = 28.0
    cu_data.sensor_width = 36.0
    cu_data.clip_start = 0.05
    cu_data.clip_end = 100.0

    cu_pos = Vector((-0.18, -2.88, 1.12))
    cu_target = Vector((-0.22, -1.65, 0.96))
    cu_obj = bpy.data.objects.new("Camera_Closeup_Dining", cu_data)
    cu_obj.location = cu_pos
    cu_obj.rotation_euler = (cu_target - cu_pos).normalized().to_track_quat("-Z", "Y").to_euler()
    col.objects.link(cu_obj)

    # 3) Camera_Balcony: exterior 3/4 view showing the complete balcony
    bal_data = bpy.data.cameras.new("Camera_Balcony_Data")
    bal_data.lens = 24.0
    bal_data.sensor_width = 36.0
    bal_data.clip_start = 0.05
    bal_data.clip_end = 100.0

    bal_pos = Vector((2.55, 2.75, 2.05))
    bal_target = Vector((-0.25, 0.65, 0.90))
    bal_obj = bpy.data.objects.new("Camera_Balcony", bal_data)
    bal_obj.location = bal_pos
    bal_obj.rotation_euler = (bal_target - bal_pos).normalized().to_track_quat("-Z", "Y").to_euler()
    col.objects.link(bal_obj)

    scene.camera = cam_obj

    # Sun_Afternoon
    sun_data = bpy.data.lights.new("Sun_Afternoon_Data", type="SUN")
    sun_data.energy = 6.8
    sun_data.angle = math.radians(1.6)
    sun_data.color = (1.0, 0.96, 0.90)

    sun_obj = bpy.data.objects.new("Sun_Afternoon", sun_data)
    sun_obj.location = (2.5, 2.5, 2.5)
    sun_dir = Vector((-0.34, -0.84, -0.38)).normalized()
    sun_obj.rotation_euler = sun_dir.to_track_quat("-Z", "Y").to_euler()
    col.objects.link(sun_obj)

    # Interior fill
    fill_data = bpy.data.lights.new("Interior_Bounce_Fill", type="AREA")
    fill_data.energy = 22.0
    fill_data.size = 2.2
    fill_data.color = (0.94, 0.96, 1.0)
    fill_obj = bpy.data.objects.new("Interior_Bounce_Fill", fill_data)
    fill_obj.location = (0.05, -2.95, 2.15)
    fill_dir = Vector((0.0, 1.0, -0.45)).normalized()
    fill_obj.rotation_euler = fill_dir.to_track_quat("-Z", "Y").to_euler()
    col.objects.link(fill_obj)

    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 48
    if hasattr(scene.cycles, "use_denoising"):
        scene.cycles.use_denoising = True
    scene.render.resolution_x = 1920
    scene.render.resolution_y = 1080
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"

    try:
        scene.view_settings.view_transform = "AgX"
        scene.view_settings.look = "AgX - Medium Contrast"
    except Exception:
        scene.view_settings.view_transform = "Filmic"

    return cam_obj, cu_obj, bal_obj


def main():
    reset_scene()

    col_arch = get_or_create_collection("01_Architecture")
    col_kitchen = get_or_create_collection("02_Kitchen_Units")
    col_dining = get_or_create_collection("03_Dining_Furniture")
    col_props = get_or_create_collection("04_Props_Blockout")
    col_cam = get_or_create_collection("05_Camera_And_Light")
    col_chars = get_or_create_collection("06_Characters")
    col_cake = get_or_create_collection("07_Cake_And_WineGlasses")

    mats = {
        "wall": make_clay_material("Clay_White", (0.86, 0.86, 0.86), roughness=0.78),
        "trim": make_clay_material("Clay_SoftGrey", (0.72, 0.72, 0.72), roughness=0.68),
        "accent": make_clay_material("Clay_Accent", (0.34, 0.34, 0.34), roughness=0.58),
        "glass": make_clay_material("Clay_Glass", (0.95, 0.97, 1.0), roughness=0.05, alpha=0.14),
    }

    build_architecture(col_arch, mats)
    build_kitchen_units(col_kitchen, mats)
    build_dining_furniture(col_dining, mats)
    build_props_blockout(col_props, mats)
    cam_main, cam_closeup, cam_balcony = setup_camera_and_lighting(col_cam)
    build_characters(col_chars, mats)
    build_cake_and_wineglasses(col_cake, mats)

    scene = bpy.context.scene
    scene.camera = cam_main
    scene.render.resolution_percentage = 100
    bpy.ops.wm.save_as_mainfile(filepath=str(BLEND_PATH))

    # Render previews at 960x540
    scene.render.resolution_percentage = 50
    scene.camera = cam_main
    scene.render.filepath = str(PREVIEW_MAIN_PATH)
    bpy.ops.render.render(write_still=True)

    scene.camera = cam_closeup
    scene.render.filepath = str(PREVIEW_CLOSEUP_PATH)
    bpy.ops.render.render(write_still=True)

    scene.camera = cam_balcony
    scene.render.filepath = str(PREVIEW_BALCONY_PATH)
    bpy.ops.render.render(write_still=True)

    # Restore Camera_Main & 100% resolution in saved .blend
    scene.camera = cam_main
    scene.render.resolution_percentage = 100
    bpy.ops.wm.save_as_mainfile(filepath=str(BLEND_PATH))

    print(f"Saved blend file: {BLEND_PATH}")
    print(f"Rendered main preview: {PREVIEW_MAIN_PATH}")
    print(f"Rendered closeup preview: {PREVIEW_CLOSEUP_PATH}")
    print(f"Rendered balcony preview: {PREVIEW_BALCONY_PATH}")


if __name__ == "__main__":
    main()
