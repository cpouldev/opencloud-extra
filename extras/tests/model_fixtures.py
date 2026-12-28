"""Generate Blender and GLB fixtures from the factory-startup scene."""

from pathlib import Path
import sys

import bpy


root = Path(sys.argv[-1])
bpy.ops.wm.save_as_mainfile(filepath=str(root / "stored.blend"), compress=True)
cube = bpy.data.objects["Cube"]
cube.location = (24, -10, 4)
cube.scale = (1.5, 1, 0.75)
for obj in list(bpy.context.scene.objects):
    if obj != cube:
        bpy.data.objects.remove(obj, do_unlink=True)

material = cube.active_material
material.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.8, 0.04, 0.02, 1)
bpy.context.preferences.filepaths.file_preview_type = "NONE"
bpy.ops.wm.save_as_mainfile(filepath=str(root / "scene.blend"), compress=True)
bpy.ops.export_scene.gltf(filepath=str(root / "object.glb"), export_format="GLB")

# A second project only links the first file. The thumbnail worker may read
# its input, but must not be able to pull geometry from the adjacent project.
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.context.preferences.filepaths.file_preview_type = "NONE"
with bpy.data.libraries.load(str(root / "scene.blend"), link=True) as (_, linked):
    linked.objects = ["Cube"]
bpy.context.collection.objects.link(linked.objects[0])
bpy.ops.wm.save_as_mainfile(filepath=str(root / "linked.blend"), relative_remap=False)
