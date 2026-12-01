# UBE Tailor - Copyright (C) 2026 Desertravel. Licensed under the GNU GPL v3 or later (see LICENSE).
# Stage 1 (vanilla -> CBBE 3BA), ported from the HIMBO -> UBE male fork's generic project writer.
"""Step 1 of a UBE male project: the armor nif with the UBE male reference shapes (body / hands / feet) added.

add_refs(src, dst, parts, rename): copies the armor nif (all blocks kept by nifly), renames its old body shapes and
adds each UBE reference shape with its skin, bones, weights, partitions and shader.
"""
import ctypes
import os

from nifly_env import NifFile


def _copy_struct(buf):
    new = type(buf)()
    ctypes.pointer(new)[0] = buf
    return new


def add_refs(src, dst, parts, rename=None):
    """Copy armor nif src -> dst, renaming shapes in `rename` {old: new} and adding the shape `part.shape` of each
    reference part's nif under its own name."""
    nif = NifFile(src)
    for old, newname in (rename or {}).items():
        sh = nif.shape_dict[old]
        sh.name = newname
        sh.write_properties()
    files = {}
    for p in parts:
        if p.nif not in files:
            files[p.nif] = NifFile(p.nif)
        _copy_shape(files[p.nif], nif, p.shape)
    nif.filepath = dst
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    nif.save()
    return dst


def _copy_shape(ref, nif, shape_name):
    b = ref.shape_dict[shape_name]
    if shape_name in nif.shape_dict:
        raise ValueError(f"target already has a {shape_name} shape")
    new = nif.createShapeFromData(shape_name, b.verts, b.tris, b.uvs, b.normals,
                                  props=_copy_struct(b.properties), parent=nif.rootNode)
    new.skin()
    new.set_global_to_skin(b.global_to_skin)
    for bone in b.bone_names:
        node = ref.nodes.get(bone)
        parent = node.parent.name if node is not None and node.parent is not None else None
        xf = node.transform if node is not None else None
        new.add_bone(bone, xf, parent if parent and parent != ref.rootNode.name else None)
    weights = b.bone_weights
    for bone in b.bone_names:
        new.set_skin_to_bone_xform(bone, b.get_shape_skin_to_bone(bone))
        new.setShapeWeights(bone, weights.get(bone, []))
    sh = new.shader
    sh._properties = _copy_struct(b.shader.properties)
    sh.name = b.shader.name or ""
    new.save_shader_attributes()
    for slot, path in b.textures.items():
        if path:
            new.set_texture(slot, path)
    if b.partitions:
        new.set_partitions(b.partitions, b.partition_tris)
