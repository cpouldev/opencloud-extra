"""Prefer a saved preview. Only run Blender for a model that needs a still."""

import base64
import ctypes
import errno
import gzip
import json
import os
from pathlib import Path
import re
import struct

from PIL import Image


MAX_GLB_JSON = 8 * 1024 * 1024
IMAGE_SUFFIX = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}


def blend_stream(source):
    with source.open("rb") as stream:
        magic = stream.read(4)
    if magic.startswith(b"\x1f\x8b"):
        return gzip.open(source, "rb")
    if magic == b"\x28\xb5\x2f\xfd":
        from compression import zstd
        return zstd.open(source, options={zstd.DecompressionParameter.window_log_max: 26})
    return source.open("rb")


def blend_thumbnail(stream):
    # Legacy BHead4/SmallBHead8 store a 32-bit length after the block code.
    # LargeBHead8 (file format 01) moved the 64-bit length past the pointer.
    header = stream.read(12)
    if re.fullmatch(rb"BLENDER[-_]v\d{3}", header):
        block = struct.Struct("<4si16x" if header[7:8] == b"-" else "<4si12x")
    elif header == b"BLENDER17-01" and re.fullmatch(rb"v\d{4}", stream.read(5)):
        block = struct.Struct("<4s12xq8x")
    else:
        raise ValueError("unsupported Blender file header")

    # Blender writes the file thumbnail before GLOB. Never scan scene data
    # for arbitrary TEST bytes or expand the rest of a compressed project.
    for _ in range(1024):
        code, length = block.unpack(stream.read(block.size))
        if code == b"REND" and 0 <= length <= 1024:
            stream.read(length)
            continue
        if code == b"GLOB":
            return None
        if code != b"TEST" or length < 8:
            raise ValueError("unexpected Blender header block")
        width, height = struct.unpack("<ii", stream.read(8))
        if not (0 < width <= 4096 and 0 < height <= 4096 and length == 8 + width * height * 4):
            raise ValueError("invalid Blender thumbnail dimensions")
        return Image.frombytes("RGBA", (width, height), stream.read(length - 8), "raw", "RGBA", 0, -1)
    raise ValueError("too many Blender header blocks")


def unsigned(value):
    if type(value) is not int or value < 0:
        raise ValueError("invalid GLB reference")
    return value


def glb_thumbnail(stream, size, limit):
    magic, version, total, length, tag = struct.unpack("<4sIII4s", stream.read(20))
    if (magic != b"glTF" or version != 2 or total != size or tag != b"JSON"
            or length % 4 or length > min(MAX_GLB_JSON, size - 20)):
        raise ValueError("invalid or oversized GLB header")
    document = json.loads(stream.read(length).decode("utf-8"))
    asset = document["asset"]
    if asset.get("version") not in {"2.0", "2.1"}:
        raise ValueError("unsupported glTF version")

    # asset.thumbnail is an image index. Some 2.0 exporters instead put
    # a data URL in asset.extras.thumbnail. Never pick an arbitrary texture.
    thumbnail = asset.get("thumbnail")
    if thumbnail is None and isinstance(asset.get("extras"), dict):
        thumbnail = asset["extras"].get("thumbnail")
    if thumbnail is None:
        for group in ("buffers", "images"):
            for entry in document.get(group, []):
                if "uri" in entry and not entry["uri"].startswith("data:"):
                    raise ValueError("external GLB resources are unavailable")
        if not document.get("meshes"):
            raise ValueError("GLB has no thumbnail or meshes")
        return None

    image = {"uri": thumbnail} if isinstance(thumbnail, str) else document["images"][unsigned(thumbnail)]
    if "uri" in image:
        prefix, _, data = image["uri"].partition(",")
        match = re.fullmatch(r"data:(image/\w+);base64", prefix)
        if not match or match[1] not in IMAGE_SUFFIX:
            raise ValueError("unsupported GLB thumbnail URI")
        return base64.b64decode(data, validate=True), IMAGE_SUFFIX[match[1]]

    view = document["bufferViews"][unsigned(image["bufferView"])]
    buffer = document["buffers"][0]
    offset, count = unsigned(view.get("byteOffset", 0)), unsigned(view["byteLength"])
    binary_length, tag = struct.unpack("<I4s", stream.read(8))
    if (tag != b"BIN\0" or binary_length % 4 or stream.tell() + binary_length > size
            or unsigned(view["buffer"]) != 0 or "uri" in buffer or not 0 < count <= limit
            or not offset + count <= unsigned(buffer["byteLength"]) <= binary_length):
        raise ValueError("invalid GLB thumbnail range")
    stream.seek(offset, 1)
    if image.get("mimeType") not in IMAGE_SUFFIX:
        raise ValueError("unsupported GLB thumbnail format")
    return stream.read(count), IMAGE_SUFFIX[image["mimeType"]]


def landlock_abi():
    import seccomp

    # Query the running kernel, which may be older than the container's headers.
    syscall = seccomp.resolve_syscall(seccomp.Arch.NATIVE, "landlock_create_ruleset")
    abi = ctypes.CDLL(None, use_errno=True).syscall(syscall, None, 0, 1)  # LANDLOCK_CREATE_RULESET_VERSION
    if abi < 0:
        raise OSError(ctypes.get_errno(), "cannot query the Landlock ABI")
    return abi


def model_sandbox(renderer, script, abi):
    import seccomp

    if abi < 1:
        raise ValueError("model rendering requires Landlock")
    rights = ("execute,write-file,read-file,read-dir,remove-dir,remove-file,make-char,"
              "make-dir,make-reg,make-sock,make-fifo,make-block,make-sym")
    scratch = "read-file,read-dir,write-file,make-reg,make-dir,remove-file,remove-dir"
    policy = seccomp.SyscallFilter(defaction=seccomp.ALLOW)
    policy.add_rule(seccomp.ERRNO(errno.ENOSYS), "socket")
    if abi >= 2:
        rights += ",refer"
    if abi >= 3:
        rights += ",truncate"
        scratch += ",truncate"
    else:
        # Older Landlock cannot mediate truncation. Block direct truncation
        # and read-only opens with O_TRUNC. Landlock checks writable opens.
        # openat2 uses a pointer for flags, which seccomp cannot inspect.
        for name in ("truncate", "ftruncate", "openat2", "io_uring_setup"):
            policy.add_rule(seccomp.ERRNO(errno.ENOSYS), name)
        for name, index in (("open", 1), ("openat", 2)):
            if seccomp.resolve_syscall(seccomp.Arch.NATIVE, name) >= 0:
                policy.add_rule(seccomp.ERRNO(errno.EACCES), name, seccomp.Arg(
                    index, seccomp.MASKED_EQ, os.O_ACCMODE | os.O_TRUNC, os.O_RDONLY | os.O_TRUNC))
    if abi >= 5:
        rights += ",ioctl-dev"

    filters = renderer.work / "model.bpf"
    with filters.open("wb") as stream:
        policy.export_bpf(stream)
    return [
        "setpriv", "--no-new-privs", "--seccomp-filter", filters, "--landlock-access", "fs:" + rights,
        "--landlock-rule", "path-beneath:read-file,execute:/usr/bin/blender-headless",
        "--landlock-rule", "path-beneath:read-file,read-dir,execute:/lib",
        "--landlock-rule", "path-beneath:read-file,read-dir:/usr/lib",
        "--landlock-rule", "path-beneath:read-file,read-dir:/usr/share/blender",
        "--landlock-rule", f"path-beneath:read-file:{script}",
        "--landlock-rule", f"path-beneath:read-file:{renderer.source}",
        "--landlock-rule", f"path-beneath:{scratch}:{renderer.work}",
    ]


def render_model(kind, renderer, limit):
    if renderer.source.suffix.lower() != "." + kind:
        raise ValueError("model type does not match the file extension")
    if kind == "blend":
        with blend_stream(renderer.source) as stream:
            image = blend_thumbnail(stream)
        if image is not None:
            image.thumbnail((renderer.size, renderer.size), Image.Resampling.LANCZOS)
            image.save(renderer.output, "PNG")
            return
    else:
        with renderer.source.open("rb") as stream:
            preview = glb_thumbnail(stream, renderer.source.stat().st_size, limit)
        if preview is not None:
            return renderer.embedded(*preview)

    # Run only our script. Deny sockets, limit reads to Blender's runtime
    # and this input, and grant writes only in this request's scratch space.
    # A missing sandbox or unsupported kernel must fail closed.
    script = Path(__file__).with_name("opencloud_extra_blender.py")
    destination = renderer.work / "model.png"
    renderer.run([
        *model_sandbox(renderer, script, landlock_abi()),
        "/usr/bin/blender-headless", "--background", "--factory-startup", "--disable-autoexec",
        "--disable-depsgraph-on-file-load", "--offline-mode", "--threads", "2",
        "--python-exit-code", "1", "--python", script, "--", renderer.source, destination, renderer.size,
    ], timeout=60)
    renderer.finish(destination)
