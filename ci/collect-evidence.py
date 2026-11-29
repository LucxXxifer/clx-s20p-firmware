#!/usr/bin/env python3
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tarfile


def fail(message):
    raise RuntimeError(message)


def copy_file(source, destination):
    if not source.is_file():
        fail("required file missing: " + str(source))
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def copy_bin(source, destination, root, ancestors=()):
    resolved = source.resolve(strict=True)
    if not resolved.is_relative_to(root):
        fail("bin symlink escapes build tree: " + str(source))
    if resolved.is_dir():
        if resolved in ancestors:
            fail("bin symlink cycle: " + str(source))
        destination.mkdir(parents=True, exist_ok=True)
        for child in sorted(source.iterdir()):
            copy_bin(child, destination / child.name, root, ancestors + (resolved,))
    elif resolved.is_file():
        copy_file(source, destination)
    else:
        fail("unsupported bin entry or broken symlink: " + str(source))


def run(arguments):
    result = subprocess.run([str(argument) for argument in arguments],
                            capture_output=True, text=True)
    if result.returncode:
        fail("command failed: " + str(arguments[0]) + "\n" + result.stderr[-6000:])
    return result.stdout


def fdt_nodes(data):
    if len(data) < 40:
        fail("truncated FIT/DTB")
    header = struct.unpack_from(">10I", data)
    magic, total, structure_offset, strings_offset = header[:4]
    if magic != 0xD00DFEED or total > len(data):
        fail("invalid FIT/DTB header")
    strings = data[strings_offset:strings_offset + header[8]]
    cursor, end = structure_offset, structure_offset + header[9]
    stack, nodes = [], {}
    while cursor + 4 <= end:
        token = struct.unpack_from(">I", data, cursor)[0]
        cursor += 4
        if token == 1:
            terminator = data.index(b"\0", cursor, end)
            stack.append(data[cursor:terminator].decode())
            nodes["/" + "/".join(stack[1:])] = {}
            cursor = (terminator + 4) & ~3
        elif token == 2:
            if not stack:
                fail("invalid DTB node nesting")
            stack.pop()
        elif token == 3:
            length, name_offset = struct.unpack_from(">II", data, cursor)
            cursor += 8
            if not stack or cursor + length > end or name_offset >= len(strings):
                fail("invalid FIT property")
            name = strings[name_offset:strings.index(b"\0", name_offset)].decode()
            nodes["/" + "/".join(stack[1:])][name] = data[cursor:cursor + length]
            cursor = (cursor + length + 3) & ~3
        elif token == 4:
            continue
        elif token == 9:
            return nodes, total
        else:
            fail("invalid FIT token")
    fail("FIT has no end token")


def selected_dtb(kernel):
    data = kernel.read_bytes()
    nodes, total = fdt_nodes(data)
    configurations = nodes.get("/configurations", {})
    default = configurations.get("default", b"").rstrip(b"\0").decode()
    config = nodes.get("/configurations/" + default, {})
    image_name = config.get("fdt", b"").rstrip(b"\0").decode()
    image = nodes.get("/images/" + image_name, {})
    if image.get("type", b"").rstrip(b"\0") != b"flat_dt":
        fail("default FIT configuration does not select a DTB")
    device_tree = image.get("data")
    if device_tree is None:
        def integer(value):
            if len(value) not in (4, 8):
                fail("invalid external FIT data offset")
            return int.from_bytes(value, "big")

        length = integer(image.get("data-size", b""))
        if "data-position" in image:
            offset = integer(image["data-position"])
        else:
            offset = ((total + 3) & ~3) + integer(image.get("data-offset", b""))
        device_tree = data[offset:offset + length]
        if len(device_tree) != length:
            fail("truncated external DTB")
    fdt_nodes(device_tree)
    return device_tree


def extract_image(image, inspection):
    found = {}
    destinations = {"kernel": "kernel.fit", "root": "rootfs.squashfs"}
    with tarfile.open(image, "r:*") as archive:
        for member in archive:
            parts = member.name.rstrip("/").split("/")
            if parts[-1] not in destinations:
                continue
            if len(parts) != 2 or not parts[0].startswith("sysupgrade-") or not member.isfile():
                fail("invalid sysupgrade image member: " + member.name)
            if parts[-1] in found:
                fail("duplicate sysupgrade image member: " + parts[-1])
            source = archive.extractfile(member)
            if source is None:
                fail("cannot read sysupgrade image member: " + member.name)
            destination = inspection / destinations[parts[-1]]
            with source, destination.open("wb") as sink:
                shutil.copyfileobj(source, sink)
            found[parts[-1]] = destination
    if set(found) != set(destinations):
        fail("sysupgrade image must contain kernel and root members")
    (inspection / "board.dtb").write_bytes(selected_dtb(found["kernel"]))
    return found


def installed_packages(path):
    root = path.parents[3].resolve()
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        fail("installed package database escapes extracted rootfs")
    packages = {}
    for block in path.read_text().strip().split("\n\n"):
        fields = dict(line.split(":", 1) for line in block.splitlines() if ":" in line)
        if "P" in fields and "V" in fields:
            packages[fields["P"]] = fields["V"]
    return packages


def collect(build, output):
    build = build.resolve(strict=True)
    output = output.resolve()
    if build == output or output.is_relative_to(build):
        fail("OUTPUT_DIR must be outside BUILD_DIR")

    for directory in ("provenance", "reports", "logs", "metadata", "public-keys",
                      "host-tools", "inspection"):
        (output / directory).mkdir(parents=True, exist_ok=True)

    source_bin = build / "bin"
    copy_bin(source_bin, output / "bin", source_bin.resolve(strict=True))
    copy_file(build / ".config", output / "metadata/final.config")
    copy_file(build / "public-key.pem", output / "public-keys/public-key.pem")
    optional_usign_key = build / "key-build.pub"
    if optional_usign_key.is_file():
        copy_file(optional_usign_key, output / "public-keys/key-build.pub")

    host = build / "staging_dir/host/bin"
    copy_file(host / "apk", output / "host-tools/apk")
    copy_file(host / "fwtool", output / "host-tools/fwtool")

    images = sorted((source_bin / "targets/mediatek/filogic").glob(
        "*s20p*squashfs-sysupgrade.bin"))
    if len(images) != 1:
        fail("expected one S20P sysupgrade image, found " + str(len(images)))
    inspection = output / "inspection"
    run([host / "fwtool", "-i", inspection / "fwtool-metadata.json", images[0]])
    extract_image(images[0], inspection)

    kernels = sorted(build.glob("build_dir/target-*/linux-mediatek_filogic/linux-*/.config"))
    if len(kernels) != 1:
        fail("expected one filogic kernel .config, found " + str(len(kernels)))
    kernel_dir = kernels[0].parent
    for name in (".config", "Module.symvers"):
        copy_file(kernel_dir / name, output / "metadata/kernel" / name)
    for name in (".vermagic", "include/config/kernel.release"):
        source = kernel_dir / name
        if source.is_file():
            copy_file(source, output / "metadata/kernel" / Path(name).name)

    image_dir = images[0].parent
    for name in ("config.buildinfo", "feeds.buildinfo", "version.buildinfo"):
        copy_file(image_dir / name, output / "metadata/buildinfo" / name)

    unsquashfs = host / "unsquashfs4"
    rootfs = inspection / "rootfs"
    rootfs_image = inspection / "rootfs.squashfs"
    listing = run([unsquashfs, "-lln", rootfs_image])
    (output / "metadata/squashfs-listing.txt").write_text(listing)
    console = "dev/console"
    console_entries = run([unsquashfs, "-lln", "-no-wildcards", "-max-depth", "2",
                           rootfs_image, console]).splitlines()
    extract = [unsquashfs, "-no-progress", "-d", rootfs]
    if (len(console_entries) == 3 and console_entries[-1].startswith("c")
            and console_entries[-1].endswith(" squashfs-root/" + console)):
        extract.extend(["-no-wildcards", "-excludes", rootfs_image, console])
    else:
        extract.append(rootfs_image)
    run(extract)
    packages = installed_packages(rootfs / "lib/apk/db/installed")
    package_rows = [{"name": name, "version": version}
                    for name, version in sorted(packages.items())]
    (inspection / "installed-packages.json").write_text(
        json.dumps({"packages": package_rows}, indent=2, sort_keys=True) + "\n")


def main():
    if len(sys.argv) != 3:
        print("usage: collect-evidence.py BUILD_DIR OUTPUT_DIR", file=sys.stderr)
        return 2
    try:
        collect(Path(sys.argv[1]), Path(sys.argv[2]))
    except (OSError, RuntimeError, tarfile.TarError, struct.error, ValueError) as error:
        print("collect-evidence: " + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
