#!/usr/bin/env python3
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PRIVATE = re.compile(rb"-----BEGIN (?:[A-Z0-9 ]* )?PRIVATE KEY-----")
PRIVATE_NAMES = re.compile(r"^(?:private[-_]key(?:\..*)?|key-build|"
                           r"id_(?:rsa|dsa|ecdsa|ed25519)(?:\.pem)?|"
                           r"dropbear_.*_host_key|ssh_host_.*_key)$")
PUBLIC_KEY_POLICY = json.loads(Path(__file__).with_name("public-test-keys.json").read_text())
PUBLIC_TEST_HASHES = {row["sha256"]: row["bytes"] for row in PUBLIC_KEY_POLICY["vectors"]}
PUBLIC_RAW_SAMPLES = PUBLIC_KEY_POLICY.get("go_samples", []) + PUBLIC_KEY_POLICY.get("placeholders", [])
MAX_PUBLIC_KEY = max([*PUBLIC_TEST_HASHES.values(), *[row["bytes"] for row in PUBLIC_RAW_SAMPLES]])


def check_mobile_packages(config_path, packages_path):
    config = {}
    for line in config_path.read_text().splitlines():
        if line.startswith("CONFIG_PACKAGE_") and "=" in line:
            symbol, value = line.split("=", 1)
            config[symbol] = value
    packages = set()
    for line in packages_path.read_text().splitlines():
        name = line.split("#", 1)[0].strip()
        if name:
            if config.get("CONFIG_PACKAGE_" + name) not in {"y", "m"}:
                raise ValueError("mobile USB package is not enabled: " + name)
            packages.add(name)
    return packages


def run_apk(apk, *arguments):
    try:
        result = subprocess.run([str(apk), *map(str, arguments)], text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as error:
        raise ValueError("cannot run apk: " + str(error)) from error
    if result.returncode:
        detail = result.stderr.strip() or "exit " + str(result.returncode)
        raise ValueError("apk command failed: " + detail)
    return result.stdout


def check_signed_evidence(evidence, config_path, required_packages):
    public_key_path = evidence / "public-keys/public-key.pem"
    if public_key_path.is_symlink() or not public_key_path.is_file():
        raise ValueError("public-keys/public-key.pem is missing or is a symlink")
    public_key = public_key_path.read_bytes()
    root = (evidence / "inspection/rootfs").resolve()
    keyring = root / "etc/apk/keys"
    if not keyring.resolve().is_relative_to(root) or not keyring.is_dir():
        raise ValueError("image rootfs keyring is missing or escapes rootfs")
    trusted = False
    for key in sorted(keyring.iterdir()):
        if not key.resolve().is_relative_to(root):
            raise ValueError("image keyring entry escapes rootfs: " + str(key))
        if key.is_file() and key.read_bytes() == public_key:
            trusted = True
    if not trusted:
        raise ValueError("image rootfs keyring has no byte-identical public key")

    apk = evidence / "host-tools/apk"
    if apk.is_symlink() or not apk.is_file():
        raise ValueError("same-build host apk is missing or is a symlink")
    bin_directory = evidence / "bin"
    indexed_feeds = {index.parent for index in bin_directory.rglob("packages.adb")}
    apk_feeds = {package.parent for package in bin_directory.rglob("*.apk")}
    missing_indexes = sorted(apk_feeds - indexed_feeds)
    if missing_indexes:
        raise ValueError("APK feed directory is missing packages.adb: " +
                         ", ".join(str(feed) for feed in missing_indexes))
    feeds = sorted(indexed_feeds)
    if not feeds:
        raise ValueError("no APK feed indexes found under bin")
    configured_arch = re.search(r'^CONFIG_TARGET_ARCH_PACKAGES="([^"]+)"$',
                                config_path.read_text(), re.M)
    signed_package_names = set()
    for feed in feeds:
        index = feed / "packages.adb"
        run_apk(apk, "--keys-dir", public_key_path.parent, "verify", index)
        try:
            metadata = json.loads(run_apk(apk, "adbdump", "--format", "json", index))
        except json.JSONDecodeError as error:
            raise ValueError("invalid APK index metadata: " + str(index)) from error
        records = metadata.get("packages") if isinstance(metadata, dict) else None
        if not isinstance(records, list) or not records:
            raise ValueError("APK index metadata is empty or invalid: " + str(index))
        identities = {}
        names = []
        for record in records:
            if not isinstance(record, dict):
                raise ValueError("APK index package metadata is invalid: " + str(index))
            name, version = record.get("name"), record.get("version")
            if not isinstance(name, str) or not name or not isinstance(version, str) or not version:
                raise ValueError("APK index package metadata is incomplete: " + str(index))
            identities[(name, version)] = record
            names.append(name)
            signed_package_names.add(name)
        if len(set(names)) != len(names):
            raise ValueError("signed index has duplicate package names: " + str(index))

        packages = sorted(feed.glob("*.apk"))
        found = set()
        for package in packages:
            try:
                package_data = json.loads(run_apk(apk, "adbdump", "--format", "json", package))
            except json.JSONDecodeError as error:
                raise ValueError("invalid APK metadata: " + str(package)) from error
            info = package_data.get("info") if isinstance(package_data, dict) else None
            if not isinstance(info, dict):
                raise ValueError("APK metadata is incomplete: " + str(package))
            identity = (info.get("name"), info.get("version"))
            expected = identities.get(identity)
            if expected is None:
                raise ValueError("APK is missing from signed index: " + str(package))
            package_info = {key: value for key, value in info.items() if key != "hashes"}
            index_info = {key: value for key, value in expected.items()
                          if key not in {"hashes", "file-size"}}
            if package_info != index_info:
                raise ValueError("signed index metadata differs from APK metadata: " + str(package))
            found.add(identity)
        if found != set(identities):
            raise ValueError("signed index metadata lists missing APKs: " + str(feed))

        architectures = {record.get("arch") for record in records} - {"all", "noarch", None}
        if configured_arch:
            architecture = configured_arch[1]
        elif len(architectures) == 1:
            architecture = next(iter(architectures))
        else:
            raise ValueError("cannot determine target APK architecture: " + str(feed))
        with tempfile.TemporaryDirectory(prefix="s20p-minimal-check-") as temporary:
            temporary = Path(temporary)
            apk_root, fetched = temporary / "apk-root", temporary / "fetched"
            keys = apk_root / "keys"
            keys.mkdir(parents=True)
            shutil.copyfile(public_key_path, keys / "public-key.pem")
            fetched.mkdir()
            for start in range(0, len(names), 64):
                run_apk(apk, "--root", apk_root, "--keys-dir", "keys", "--arch", architecture,
                        "--no-network", "--repositories-file", "/dev/null", "--repository", index,
                        "fetch", "--output", fetched, *names[start:start + 64])

    missing = sorted(required_packages - signed_package_names)
    if missing:
        raise ValueError("mobile USB packages missing from signed feeds: " + ", ".join(missing))


def check_publication_file(path):
    if PRIVATE_NAMES.fullmatch(path.name) or path.suffix == ".key":
        raise ValueError("private-key filename in evidence: " + str(path))
    with path.open("rb") as stream:
        tail = b""
        while True:
            chunk = stream.read(1024 * 1024)
            data = tail + chunk
            for marker in PRIVATE.finditer(data):
                if marker.end() == len(data) and chunk:
                    continue
                position = stream.tell()
                offset = position - len(data) + marker.start()
                stream.seek(offset)
                raw = stream.read(MAX_PUBLIC_KEY + 1)
                stream.seek(position)
                value = raw.split(b"\0", 1)[0]
                digest = hashlib.sha256(value).hexdigest()
                known_vector = value == marker.group() or PUBLIC_TEST_HASHES.get(digest) == len(value)
                known_sample = any(len(raw) >= row["bytes"] and
                                   hashlib.sha256(raw[:row["bytes"]]).hexdigest() == row["sha256"]
                                   for row in PUBLIC_RAW_SAMPLES)
                if not known_vector and not known_sample:
                    raise ValueError("private-key content in evidence: " + str(path))
            if not chunk:
                return
            tail = data[-128:]


def check_private_keys(evidence):
    for path in evidence.rglob("*"):
        if path.is_file() and not path.is_symlink():
            check_publication_file(path)


def main():
    parser = argparse.ArgumentParser(description="Run the CLX-S20P minimal checks.")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--mobile-usb-packages", type=Path, required=True)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--config-only", action="store_true")
    args = parser.parse_args()
    try:
        required_packages = check_mobile_packages(args.config, args.mobile_usb_packages)
        if not args.config_only:
            check_signed_evidence(args.evidence_dir, args.config, required_packages)
            check_private_keys(args.evidence_dir)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print("minimal-check: " + str(error), file=sys.stderr)
        return 1
    print("minimal-check: pass")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
