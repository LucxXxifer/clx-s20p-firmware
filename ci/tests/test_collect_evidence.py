import io
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[2]
COLLECTOR = REPO / "ci/collect-evidence.py"
MINIMAL_CHECK = REPO / "ci/minimal-check.py"
MOBILE_PACKAGES = REPO / "ci/mobile-usb-packages.txt"


def make_fdt(node_spec):
    strings = bytearray()
    offsets = {}
    tree = bytearray()

    def word(value):
        return struct.pack(">I", value)

    def pad(data):
        return data + b"\0" * (-len(data) % 4)

    def add_node(name, properties, children):
        tree.extend(word(1) + pad(name.encode() + b"\0"))
        for property_name, value in properties.items():
            if property_name not in offsets:
                offsets[property_name] = len(strings)
                strings.extend(property_name.encode() + b"\0")
            tree.extend(word(3) + word(len(value)) + word(offsets[property_name]) + pad(value))
        for child in children:
            add_node(*child)
        tree.extend(word(2))

    add_node(*node_spec)
    tree.extend(word(9))
    structure_offset = 56
    return (struct.pack(">10I", 0xD00DFEED, structure_offset + len(tree) + len(strings),
                        structure_offset, structure_offset + len(tree), 40, 17, 16, 0,
                        len(strings), len(tree)) + b"\0" * 16 + tree + strings)


class CollectEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.build = self.root / "build"
        self.output = self.root / "output"
        self.feed = self.build / "bin/packages/aarch64_cortex-a53/base"
        self.target = self.build / "bin/targets/mediatek/filogic"
        self.feed.mkdir(parents=True)
        self.target.mkdir(parents=True)
        self.output.mkdir()
        self.public_key = b"-----BEGIN PUBLIC KEY-----\nfixture\n-----END PUBLIC KEY-----\n"
        package_info = {"name": "fixture-package", "version": "1-r1",
                        "arch": "aarch64_cortex-a53"}
        (self.feed / "fixture-package-1-r1.apk").write_text(json.dumps({"info": package_info}))
        (self.feed / "packages.adb").write_text(json.dumps({"packages": [package_info]}))
        config = ['CONFIG_TARGET_ARCH_PACKAGES="aarch64_cortex-a53"']
        config.extend("CONFIG_PACKAGE_{}=y".format(name)
                      for name in self.mobile_package_names())
        (self.build / ".config").write_text("\n".join(config) + "\n")
        (self.build / "public-key.pem").write_bytes(self.public_key)
        (self.build / "key-build.pub").write_text("untrusted comment: fixture\npublic\n")

        kernel = self.build / "build_dir/target-aarch64/linux-mediatek_filogic/linux-6.12"
        (kernel / "include/config").mkdir(parents=True)
        (kernel / ".config").write_text("CONFIG_TEST=y\n")
        (kernel / "Module.symvers").write_text("fixture\n")
        (kernel / ".vermagic").write_text("6.12-test\n")
        (kernel / "include/config/kernel.release").write_text("6.12-test\n")
        for name in ("config.buildinfo", "feeds.buildinfo", "version.buildinfo"):
            (self.target / name).write_text(name + "\n")

        device_tree = make_fdt(("", {"compatible": b"clx,s20p\0"}, []))
        fit = make_fdt(("", {}, [
            ("images", {}, [("fdt-1", {"type": b"flat_dt\0", "data": device_tree}, [])]),
            ("configurations", {"default": b"conf-1\0"},
             [("conf-1", {"fdt": b"fdt-1\0"}, [])]),
        ]))
        self.image = self.target / "immortalwrt-mediatek-filogic-clx_s20p-squashfs-sysupgrade.bin"
        with tarfile.open(self.image, "w") as archive:
            for name, data in (("kernel", fit), ("root", b"synthetic-squashfs")):
                member = tarfile.TarInfo("sysupgrade-clx_s20p/" + name)
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
        self.image.with_suffix(".metadata.json").write_text(json.dumps({
            "supported_devices": ["clx,s20p"], "version": {"target": "mediatek/filogic"}}))

        host = self.build / "staging_dir/host/bin"
        host.mkdir(parents=True)
        self.write_tool(host / "apk", '''
import json, pathlib, shutil, sys
args = sys.argv[1:]
if "verify" in args:
    pass
elif "adbdump" in args:
    print(pathlib.Path(args[-1]).read_text())
elif "fetch" in args:
    destination = pathlib.Path(args[args.index("--output") + 1])
    feed = pathlib.Path(args[args.index("--repository") + 1]).parent
    names = args[args.index("--output") + 2:]
    for package in feed.glob("*.apk"):
        if json.loads(package.read_text())["info"]["name"] in names:
            shutil.copy2(package, destination / package.name)
else:
    sys.exit("unexpected apk invocation: " + repr(args))
''')
        self.write_tool(host / "fwtool", '''
import pathlib, shutil, sys
shutil.copy2(pathlib.Path(sys.argv[-1]).with_suffix(".metadata.json"),
             pathlib.Path(sys.argv[sys.argv.index("-i") + 1]))
''')
        self.console_type = host / "console-type"
        self.console_type.write_text("absent")
        self.extract_error = host / "extract-error"
        self.write_tool(host / "unsquashfs4", '''
import pathlib, sys
tool = pathlib.Path(__file__)
console_type = tool.with_name("console-type").read_text()
args = sys.argv[1:]
image = str(tool.parents[4] / "output/inspection/rootfs.squashfs")
if "-lln" in args:
    full_listing = args == ["-lln", image]
    if not full_listing and args != ["-lln", "-no-wildcards", "-max-depth", "2", image, "dev/console"]:
        sys.exit("unexpected console lookup")
    print("drwxr-xr-x 0/0 271 2026-11-15 14:56 squashfs-root")
    print("drwxr-xr-x 0/0 30 2026-11-15 14:56 squashfs-root/dev")
    if console_type == "character":
        print("crw------- 0/0 5, 1 2026-11-15 14:56 squashfs-root/dev/console")
    elif console_type == "file":
        print("-rw------- 0/0 7 2026-11-15 14:56 squashfs-root/dev/console")
    if full_listing:
        print("drwxr-xr-x 0/0 30 2026-11-15 14:56 squashfs-root/etc")
else:
    root = pathlib.Path(sys.argv[sys.argv.index("-d") + 1])
    excludes_console = "-excludes" in sys.argv
    if excludes_console and ("-no-wildcards" not in sys.argv or sys.argv[-1] != "dev/console"):
        sys.exit("unexpected console exclusion")
    if console_type == "file" and not excludes_console:
        (root / "dev").mkdir(parents=True)
        (root / "dev/console").write_text("fixture")
    (root / "lib/apk/db").mkdir(parents=True)
    (root / "lib/apk/db/installed").write_text("P:kernel\\nV:6.12-test\\n\\n")
    key = pathlib.Path(__file__).parents[3] / "public-key.pem"
    keyring = root / "etc/apk/keys"
    keyring.mkdir(parents=True)
    (keyring / "public-key.pem").write_bytes(key.read_bytes())
    if console_type == "character" and not excludes_console:
        print("could not create character device /dev/console, because you're not superuser!", file=sys.stderr)
        sys.exit(2)
    if tool.with_name("extract-error").exists():
        print("could not write another rootfs file", file=sys.stderr)
        sys.exit(2)
''')
        (self.output / "provenance").mkdir()
        (self.output / "provenance/source.json").write_text("fixture\n")
        (self.output / "logs").mkdir()
        (self.output / "logs/build.log").write_text("fixture\n")
        (self.output / "reports").mkdir()
        (self.output / "reports/build-status.json").write_text("{}\n")

    @staticmethod
    def mobile_package_names():
        return [line.split("#", 1)[0].strip() for line in MOBILE_PACKAGES.read_text().splitlines()
                if line.split("#", 1)[0].strip()]

    @staticmethod
    def write_tool(path, source):
        path.write_text("#!/usr/bin/env python3\n" + source)
        path.chmod(0o755)

    def write_signed_feed(self, package_names):
        for package in self.feed.glob("*.apk"):
            package.unlink()
        records = []
        for package_name in package_names:
            package_info = {"name": package_name, "version": "1-r1",
                            "arch": "aarch64_cortex-a53"}
            records.append(package_info)
            (self.feed / (package_name + "-1-r1.apk")).write_text(
                json.dumps({"info": package_info}))
        (self.feed / "packages.adb").write_text(json.dumps({"packages": records}))

    def test_collector_produces_minimal_check_and_workflow_evidence(self):
        result = subprocess.run([sys.executable, str(COLLECTOR), str(self.build), str(self.output)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

        required = (
            "bin/packages/aarch64_cortex-a53/base/packages.adb",
            "public-keys/public-key.pem",
            "public-keys/key-build.pub",
            "host-tools/apk",
            "host-tools/fwtool",
            "metadata/final.config",
            "metadata/kernel/.config",
            "metadata/buildinfo/config.buildinfo",
            "provenance/source.json",
            "reports/build-status.json",
            "logs/build.log",
            "inspection/kernel.fit",
            "inspection/board.dtb",
            "inspection/rootfs.squashfs",
            "inspection/installed-packages.json",
            "inspection/fwtool-metadata.json",
            "inspection/rootfs/etc/apk/keys/public-key.pem",
        )
        for relative_path in required:
            with self.subTest(path=relative_path):
                self.assertTrue((self.output / relative_path).is_file())
        self.assertFalse((self.output / "SHA256SUMS").exists())
        for report in ("capture.json", "signed-feeds.json", "image-safety.json"):
            self.assertFalse((self.output / "reports" / report).exists())

        check = subprocess.run([
            sys.executable, str(MINIMAL_CHECK), "--config", str(self.output / "metadata/final.config"),
            "--mobile-usb-packages", str(MOBILE_PACKAGES), "--evidence-dir", str(self.output),
            "--config-only",
        ], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr + check.stdout)
        self.assertIn("minimal-check: pass", check.stdout)

    def test_collector_skips_nonroot_console_device(self):
        self.console_type.write_text("character")
        result = subprocess.run([sys.executable, str(COLLECTOR), str(self.build), str(self.output)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertFalse((self.output / "inspection/rootfs/dev/console").exists())
        listing = self.output / "metadata/squashfs-listing.txt"
        self.assertIn("squashfs-root/dev/console", listing.read_text())
        packages = json.loads((self.output / "inspection/installed-packages.json").read_text())
        self.assertEqual(packages, {"packages": [{"name": "kernel", "version": "6.12-test"}]})

    def test_collector_retains_regular_file_at_console_path(self):
        self.console_type.write_text("file")
        result = subprocess.run([sys.executable, str(COLLECTOR), str(self.build), str(self.output)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        console = self.output / "inspection/rootfs/dev/console"
        self.assertEqual(console.read_text(), "fixture")

    def test_collector_still_fails_on_other_extraction_errors(self):
        self.console_type.write_text("character")
        self.extract_error.touch()
        result = subprocess.run([sys.executable, str(COLLECTOR), str(self.build), str(self.output)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr + result.stdout)
        self.assertIn("could not write another rootfs file", result.stderr)
        self.assertFalse((self.output / "inspection/installed-packages.json").exists())

    def test_full_mode_rejects_signed_feed_missing_mobile_packages(self):
        self.write_signed_feed(["fixture-package"])
        collected = subprocess.run([sys.executable, str(COLLECTOR), str(self.build), str(self.output)],
                                   capture_output=True, text=True)
        self.assertEqual(collected.returncode, 0, collected.stderr + collected.stdout)

        check = subprocess.run([
            sys.executable, str(MINIMAL_CHECK), "--config", str(self.output / "metadata/final.config"),
            "--mobile-usb-packages", str(MOBILE_PACKAGES), "--evidence-dir", str(self.output),
        ], capture_output=True, text=True)

        self.assertEqual(check.returncode, 1, check.stderr + check.stdout)
        self.assertIn(self.mobile_package_names()[0], check.stderr)

    def test_full_mode_accepts_signed_feed_with_all_mobile_packages(self):
        self.write_signed_feed(self.mobile_package_names())
        collected = subprocess.run([sys.executable, str(COLLECTOR), str(self.build), str(self.output)],
                                   capture_output=True, text=True)
        self.assertEqual(collected.returncode, 0, collected.stderr + collected.stdout)

        check = subprocess.run([
            sys.executable, str(MINIMAL_CHECK), "--config", str(self.output / "metadata/final.config"),
            "--mobile-usb-packages", str(MOBILE_PACKAGES), "--evidence-dir", str(self.output),
        ], capture_output=True, text=True)

        self.assertEqual(check.returncode, 0, check.stderr + check.stdout)
        self.assertIn("minimal-check: pass", check.stdout)

    def test_full_mode_rejects_apk_directory_without_signed_index(self):
        self.write_signed_feed(self.mobile_package_names())
        unindexed_feed = self.build / "bin/packages/aarch64_cortex-a53/unindexed"
        unindexed_feed.mkdir()
        (unindexed_feed / "unsigned-extra.apk").write_text(json.dumps({
            "info": {"name": "unsigned-extra", "version": "1-r1",
                     "arch": "aarch64_cortex-a53"}}))
        collected = subprocess.run([sys.executable, str(COLLECTOR), str(self.build), str(self.output)],
                                   capture_output=True, text=True)
        self.assertEqual(collected.returncode, 0, collected.stderr + collected.stdout)

        check = subprocess.run([
            sys.executable, str(MINIMAL_CHECK), "--config", str(self.output / "metadata/final.config"),
            "--mobile-usb-packages", str(MOBILE_PACKAGES), "--evidence-dir", str(self.output),
        ], capture_output=True, text=True)

        self.assertEqual(check.returncode, 1, check.stderr + check.stdout)
        self.assertIn("APK feed directory is missing packages.adb", check.stderr)
        self.assertIn("aarch64_cortex-a53/unindexed", check.stderr)


if __name__ == "__main__":
    unittest.main()
