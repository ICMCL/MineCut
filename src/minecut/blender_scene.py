"""Standalone Blender Python worker, launched by minecut.anim with a JSON job."""

import json
import sys
from math import cos, radians, sin
from pathlib import Path

import bpy
from bpy_extras.anim_utils import animdata_get_channelbag_for_assigned_slot
from mathutils import Vector


def pixels(xyz):
    return Vector(xyz) / 16


def rgba(color):
    return tuple((int(color[i:i + 2], 16) / 255) ** 2.2 for i in (1, 3, 5)) + (1,)


def material(color, image=None, overlay=False, emission=0):
    name = image.name + (".outer" if overlay else ".base") if image else color
    if emission:
        name += f".emit{emission}"
    if name in bpy.data.materials:
        return bpy.data.materials[name]
    mat = bpy.data.materials.new(name)
    if not mat.node_tree:
        mat.use_nodes = True
    shader = mat.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Roughness"].default_value = .72
    shader.inputs["Specular IOR Level"].default_value = .18
    if image:
        tex = mat.node_tree.nodes.new("ShaderNodeTexImage")
        tex.location = (-450, 250)
        tex.image = image
        tex.interpolation = "Closest"
        mat.node_tree.links.new(tex.outputs["Color"], shader.inputs["Base Color"])
        if overlay:
            mat.node_tree.links.new(tex.outputs["Alpha"], shader.inputs["Alpha"])
    else:
        mat.diffuse_color = rgba(color)
        shader.inputs["Base Color"].default_value = rgba(color)
    if emission:
        shader.inputs["Emission Strength"].default_value = emission
        if image:
            mat.node_tree.links.new(tex.outputs["Color"], shader.inputs["Emission Color"])
        else:
            shader.inputs["Emission Color"].default_value = rgba(color)
    return mat


def node(name, parent, position, rotation=(0, 0, 0), data=None):
    obj = bpy.data.objects.new(name, data)
    bpy.context.collection.objects.link(obj)
    obj.parent = parent
    obj.location = pixels(position)
    obj.rotation_euler = tuple(map(radians, rotation))
    if data is None:
        obj.empty_display_size = .12
    return obj


def cube(name, parent, position, size, color, rotation=(0, 0, 0), offset=(0, 0, 0),
         image=None, uv=None, inflate=0, mirror=False, emission=0):
    # Each face starts at its bottom left. Order matches the skin's unwrapped strip.
    faces = [(3, 0, 4, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (4, 5, 6, 7), (3, 2, 1, 0)]
    x, y, z = (n / 2 + inflate for n in size)
    verts = [(a, b, c) for c in (-z, z) for a, b in ((-x, -y), (x, -y), (x, y), (-x, y))]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([pixels(v) + pixels(offset) for v in verts], [], faces)
    mesh.update()
    if image and uv is None:
        layer = mesh.uv_layers.new()
        for poly in mesh.polygons:
            for index, coord in zip(poly.loop_indices, ((0, 0), (1, 0), (1, 1), (0, 1))):
                layer.data[index].uv = coord
    elif image:
        u, v = uv
        w, d, h = size
        rects = [(u, v+d, d, h), (u+d, v+d, w, h), (u+d+w, v+d, d, h),
                 (u+d*2+w, v+d, w, h), (u+d, v, w, d), (u+d+w, v, w, d)]
        if mirror:
            rects[0], rects[2] = rects[2], rects[0]
        layer = mesh.uv_layers.new()
        height = 64 * image.size[1] / image.size[0]
        for poly, (left, top, width, depth) in zip(mesh.polygons, rects):
            x0, x1 = left / 64, (left + width) / 64
            if mirror:
                x0, x1 = x1, x0
            y0, y1 = 1 - (top + depth) / height, 1 - top / height
            for index, coord in zip(poly.loop_indices, ((x0, y0), (x1, y0), (x1, y1), (x0, y1))):
                layer.data[index].uv = coord
    mesh.materials.append(material(color, image, inflate > 0 or uv is None, emission))
    return node(name, parent, position, rotation, mesh)


def motions(action):
    def turns(*pairs):
        return [{"at": time, "rotation": angles} for time, angles in pairs]

    rest = [0, 0, 0]
    if action == "wave":
        return {"arm_r": turns((0, rest), (.13, [-90, 0, -25]), (.26, [-160, -37, 0]),
                               (.4, [-160, -8, 0]), (.54, [-160, -37, 0]), (.68, [-160, -8, 0]),
                               (.85, [-90, 0, -25]), (1, rest)),
                "head": turns((0, rest), (.35, [0, -9, 10]), (.75, [0, -9, 10]), (1, rest))}
    if action == "shocked_turn":
        return {"head": turns((0, [3, 0, -62]), (.3, [3, 0, -62]), (.55, [-14, -9, 30]),
                              (.68, [-5, -4, 16]), (1, [-5, -4, 16])),
                "arm_l": turns((0, rest), (.35, rest), (.6, [-52, -20, 0]), (1, [-34, -12, 0]))}
    if action == "celebrate":
        return {arm: turns((0, rest), (.12, [-90, 0, sign*24]), (.26, [-152, sign*25, 0]), (.49, [-100, sign*32, 0]),
                           (.7, [-155, sign*25, 0]), (1, rest))
                for arm, sign in [("arm_r", -1), ("arm_l", 1)]}
    if action == "walk":
        return {part: turns(*[(step/4, [angle*sign, 0, 0])
                              for step, angle in enumerate((0, 36, 0, -36, 0))])
                for part, sign in [("arm_r", 1), ("arm_l", -1), ("leg_r", -1), ("leg_l", 1)]}
    if action == "idle":
        return {"head": turns((0, rest), (.52, [4, -4, 12]), (1, rest))}
    return {}


def packed_image(path):
    if not path:
        return None
    image = bpy.data.images.load(path, check_existing=True)
    if not image.packed_file:
        image.pack()
    return image


def character(actor, nodes, tracks):
    name = actor["name"]
    root = node(name, nodes["root"], actor.get("position", [0, 0, 0]), actor.get("rotation", [0, 0, 0]))
    root.scale = (actor.get("scale", 1),) * 3
    nodes[name] = root
    image = packed_image(actor.get("skin"))
    legacy = image and image.size[0] != image.size[1]
    arm = 3 if actor.get("slim") else 4
    # name, joint position, dimensions, mesh offset, base UV, overlay UV, robot paint
    parts = [
        ("head", (0, 0, 24), (8, 8, 8), (0, 0, 4), (0, 0), (32, 0), "#19BAC0"),
        ("body", (0, 0, 12), (8, 4, 12), (0, 0, 6), (16, 16), (16, 32), "#166779"),
        ("arm_r", (-4-arm/2, 0, 22), (arm, 4, 12), (0, 0, -4), (40, 16), (40, 32), "#21B8BE"),
        ("arm_l", (4+arm/2, 0, 22), (arm, 4, 12), (0, 0, -4), (32, 48), (48, 48), "#21B8BE"),
        ("leg_r", (-2, 0, 12), (4, 4, 12), (0, 0, -6), (0, 16), (0, 32), "#263A55"),
        ("leg_l", (2, 0, 12), (4, 4, 12), (0, 0, -6), (16, 48), (0, 48), "#263A55"),
    ]
    for part, pos, size, offset, uv, outer, color in parts:
        key = name + "." + part
        mirror = legacy and part.endswith("_l")
        if mirror:
            uv = (40, 16) if part == "arm_l" else (0, 16)
        nodes[key] = cube(key, root, pos, size, color, offset=offset, image=image, uv=uv, mirror=mirror)
        if image and (not legacy or part == "head"):
            cube(key + ".outer", nodes[key], (0, 0, 0), size, color, offset=offset,
                 image=image, uv=outer, inflate=.5 if part == "head" else .25)
    if not image:
        # Original studio mascot, also usable offline with no skin or game assets.
        head = nodes[name + ".head"]
        cube("Visor", head, (0, -4, 4), (7, 1, 4), "#132339")
        cube("Aerial", head, (2, 0, 9), (1, 1, 2), "#223452")
        cube("Beacon", head, (2, 0, 10.5), (2, 2, 2), "#FF9540")
        cube("Panel", nodes[name + ".body"], (0, -2, 7), (6, 1, 5), "#ECF6EE")
        cube("Switch", nodes[name + ".body"], (0, -2.6, 7), (3, .5, 2), "#FC742C")
        for side, sign in [("r", -1), ("l", 1)]:
            cube("Eye", head, (sign * 1.6, -4.6, 4), (1.1, .3, 2), "#ADFFF2")
            cube("Ear", head, (sign * 4, 0, 4), (1.5, 4, 4), "#FFC05F")
            cube("Glove", nodes[name + ".arm_" + side], (0, 0, -8), (arm+.3, 4.3, 4.2), "#FFC05F")
            leg = nodes[name + ".leg_" + side]
            leg.scale.x = .94
            cube("Boot", leg, (0, -.5, -10), (4.1, 5.2, 4.1), "#1A858F")
    for joint, keys in motions(actor.get("action", "idle")).items():
        tracks[name + "." + joint] = keys


def model(scene, spec):
    nodes = {"root": node("root", None, (0, 0, 0))}
    tracks = {}
    for actor in spec.get("actors", []):
        character(actor, nodes, tracks)
    for block in spec.get("blocks", []):
        parent = nodes[block.get("parent", "root")]
        nodes[block["name"]] = cube(block["name"], parent, block.get("position", (0, 0, 0)),
                                    block["size"], block.get("color"), block.get("rotation", (0, 0, 0)),
                                    block.get("offset", (0, 0, 0)), image=packed_image(block.get("texture")),
                                    emission=block.get("emission", 0))
    tracks.update(spec.get("tracks", {}))
    # For loops the closing key belongs to the first frame of the next cycle.
    last = scene.frame_end + int(spec.get("loop", False))
    for name, keys in tracks.items():
        obj = nodes[name]
        for key in keys:
            frame = 1 + key["at"] * (last - 1)
            if "rotation" in key:
                obj.rotation_euler = tuple(map(radians, key["rotation"]))
                obj.keyframe_insert(data_path="rotation_euler", frame=frame)
            if "position" in key:
                obj.location = pixels(key["position"])
                obj.keyframe_insert(data_path="location", frame=frame)
        # keyframe_insert can use Bezier even with linear editor preferences.
        bag = animdata_get_channelbag_for_assigned_slot(obj.animation_data)
        if bag:
            for curve in bag.fcurves:
                for point in curve.keyframe_points:
                    point.interpolation = "LINEAR"
                curve.update()
    scene.frame_set(1)


def bounds(scene):
    points = []
    for index in range(13):
        scene.frame_set(1 + round((scene.frame_end - 1) * index / 12))
        for obj in scene.objects:
            if obj.type == "MESH":
                points.extend(obj.matrix_world @ Vector(v) for v in obj.bound_box)
    scene.frame_set(1)
    low = Vector(min(p[i] for p in points) for i in range(3))
    high = Vector(max(p[i] for p in points) for i in range(3))
    return points, (low + high) / 2, max(high-low), low.z


def frame_camera(scene, points, center, span, settings):
    yaw, pitch = radians(settings.get("yaw", 24)), radians(settings.get("pitch", 13))
    direction = Vector((sin(yaw)*cos(pitch), -cos(yaw)*cos(pitch), sin(pitch)))
    camera = scene.camera
    camera.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()
    rotation = camera.rotation_euler.to_matrix()
    target = pixels(settings["target"]) if "target" in settings else center
    camera.location = target + direction * (span * 5)
    camera.data.clip_end = max(100, span * 10)
    inv = rotation.transposed()
    ratio = scene.render.resolution_x / scene.render.resolution_y
    radius = max(max(abs(v.x), abs(v.y)*ratio) for v in (inv @ (pt - target) for pt in points))
    camera.data.ortho_scale = 2.28 * radius / settings.get("zoom", 1)


def studio(scene, background, center, span, bottom):
    scene.world = bpy.data.worlds.new("Studio")
    scene.world.color = (.43, .49, .61)
    scene.render.film_transparent = background == "transparent"
    if not scene.render.film_transparent:
        cube("Stage", None, (center.x*16, center.y*16, bottom*16-.56), (span*800, span*800, 1), background)
    for name, xyz, power, color in [
        ("Softbox", (-1.6, -2.2, 3), 155, (1, .88, .73)),
        ("Fill", (2, -1, 1.4), 65, (.62, .82, 1)),
        ("Rim", (1, 1.4, 2), 180, (.79, .93, 1)),
    ]:
        light = bpy.data.lights.new(name, "AREA")
        light.energy, light.color, light.size = power * span**2, color, span * 1.8
        obj = node(name, None, (0, 0, 0), data=light)
        obj.location = center + Vector(xyz) * span
        obj.rotation_euler = (center-obj.location).to_track_quat("-Z", "Y").to_euler()
    camera = bpy.data.cameras.new("Camera")
    camera.type = "ORTHO"
    camera.sensor_fit = "HORIZONTAL"  # frame_camera computes the horizontal dimension, even in portrait
    scene.camera = node("Camera", None, (0, 0, 0), data=camera)


def main(folder):
    job = json.loads((folder / "job.json").read_text(encoding="utf-8"))
    spec = job["scene"]
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x, scene.render.resolution_y = job["size"]
    scene.render.resolution_percentage = 100
    scene.render.fps = job["fps"]
    scene.frame_start, scene.frame_end = 1, job["frames"]
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.image_settings.compression = 15
    scene.render.use_persistent_data = True
    scene.view_settings.view_transform = "Standard"
    scene.eevee.taa_render_samples = job["samples"]
    scene.eevee.shadow_ray_count = 4
    model(scene, spec)
    points, center, span, bottom = bounds(scene)
    if job["mode"] == "build":
        # GLB players interpolate up to the closing key, MP4 and PNG only store visible frames.
        if spec.get("loop"):
            scene.frame_end += 1
        bpy.ops.export_scene.gltf(filepath=str(folder / "model.glb"), export_format="GLB",
                                  export_animation_mode="SCENE", export_anim_scene_split_object=False,
                                  export_force_sampling=True, export_anim_slide_to_zero=True)
        scene.frame_end = job["frames"]
        scene.frame_set(1)
    studio(scene, spec.get("background", "#182944"), center, span, bottom)
    camera = spec.get("camera", {})
    frame_camera(scene, points, center, span, camera)
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == "VIEW_3D":
                space = area.spaces.active
                space.region_3d.view_perspective = "CAMERA"
                space.shading.color_type = "TEXTURE"
                space.overlay.show_overlays = False
    scene.render.filepath = "//frames/"
    bpy.ops.wm.save_as_mainfile(filepath=str(folder / "scene.blend"))
    if job["mode"] == "build":
        for label, settings in [("main", camera), ("front", {"yaw": 0, "pitch": 4}),
                                ("side", {"yaw": 90, "pitch": 4}), ("back", {"yaw": 180, "pitch": 4})]:
            frame_camera(scene, points, center, span, settings)
            scene.render.filepath = str(folder / (label + ".png"))
            bpy.ops.render.render(write_still=True)
    else:
        scene.render.filepath = str(folder / "frames" / "frame_")
        bpy.ops.render.render(animation=True)


if __name__ == "__main__":
    main(Path(sys.argv[-1]))
