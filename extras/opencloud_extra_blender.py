"""Trusted script for one sandboxed, CPU-only Blender still."""

import math
from pathlib import Path
import sys

import bpy
from mathutils import Vector


def load_model(source):
    if source.suffix.lower() == ".blend":
        result = bpy.ops.wm.open_mainfile(filepath=str(source), load_ui=False, use_scripts=False)
    else:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        result = bpy.ops.import_scene.gltf(filepath=str(source))
    if "FINISHED" not in result:
        raise ValueError("could not load model")
    bpy.context.scene.render.use_simplify = True
    bpy.context.scene.render.simplify_subdivision = 2
    return bpy.context.evaluated_depsgraph_get()


def build_scene(graph):
    # Snapshot geometry and materials only. The source camera, lights, world,
    # compositor, sequencer and render/output configuration stay behind.
    scene = bpy.data.scenes.new("Preview")
    rotation = Vector((-0.65, 1, -0.55)).to_track_quat("-Z", "Y")
    view = rotation.inverted().to_matrix().to_4x4()
    bounds = []
    meshes = {}
    faces = 0
    for instance in graph.object_instances:
        obj = instance.object
        if not instance.show_self or obj.hide_render or obj.type not in {"MESH", "CURVE", "SURFACE", "FONT", "META"}:
            continue
        if obj.original not in meshes:
            meshes[obj.original] = bpy.data.meshes.new_from_object(obj)
        mesh = meshes[obj.original]
        if not mesh.polygons:
            continue
        faces += len(mesh.polygons)
        if faces > 2_000_000 or len(bounds) >= 8 * 10_000:
            raise ValueError("model exceeds preview geometry limits")
        model = bpy.data.objects.new("Model", mesh)
        model.matrix_world = instance.matrix_world
        scene.collection.objects.link(model)
        transform = view @ instance.matrix_world
        bounds.extend(transform @ Vector(corner) for corner in obj.bound_box)
    if not bounds or not all(math.isfinite(value) for point in bounds for value in point):
        raise ValueError("no finite, visible surfaces")

    # Fit the projected bounds, including world transforms and instances.
    low = Vector(map(min, zip(*bounds)))
    high = Vector(map(max, zip(*bounds)))
    span = high - low
    size = max(span.x, span.y)
    if size <= 0:
        raise ValueError("empty projection")
    camera = bpy.data.objects.new("Preview camera", bpy.data.cameras.new("Preview camera"))
    camera.data.type = "ORTHO"
    camera.data.ortho_scale = size * 1.15
    camera.data.clip_start = size * 0.001
    camera.data.clip_end = span.z + size * 4
    camera.rotation_euler = rotation.to_euler()
    camera.location = rotation @ Vector(((low.x + high.x) / 2, (low.y + high.y) / 2, high.z + size * 2))
    scene.collection.objects.link(camera)
    scene.camera = camera

    scene.world = bpy.data.worlds.new("Studio")
    scene.world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.13, 0.15, 0.18, 1)
    for direction, energy in (((-2, -4, 5), 3.0), ((2, 3, 3), 2.0)):
        light = bpy.data.objects.new("Light", bpy.data.lights.new("Light", "SUN"))
        light.data.energy = energy
        light.data.angle = 0.25
        light.rotation_euler = (-Vector(direction)).to_track_quat("-Z", "Y").to_euler()
        scene.collection.objects.link(light)
    return scene


def render(source, destination, size):
    scene = build_scene(load_model(source))
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 4
    scene.cycles.max_bounces = 3
    # Keep the denoiser's working set inside the renderer's memory budget.
    scene.cycles.use_auto_tile = True
    scene.cycles.tile_size = 768
    scene.cycles.use_denoising = True
    scene.cycles.denoising_quality = "FAST"
    scene.cycles.denoising_input_passes = "RGB"
    scene.cycles.denoising_prefilter = "NONE"
    scene.render.resolution_x = scene.render.resolution_y = size
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.filepath = destination
    bpy.ops.render.render(scene=scene.name, write_still=True)


if __name__ == "__main__":
    render(Path(sys.argv[-3]), sys.argv[-2], int(sys.argv[-1]))
