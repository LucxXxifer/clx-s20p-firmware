#!/usr/bin/env python3
"""Resolve official security components and all configured S20P plugin feeds."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import plugin_sources

HERE = Path(__file__).resolve().parent
CA_FLOOR = (20260816, 2)
GO_FLOORS = {26: 10, 27: 3}
ADGUARD_FLOOR = (0, 107, 79)
SHA = re.compile(r"[0-9a-f]{64}\Z")
COMMIT = re.compile(r"[0-9a-f]{40}\Z")
CA_REPOSITORY = "immortalwrt/immortalwrt"
QUICKSTART_REPOSITORY = "kenzok8/small-package"
QUICKSTART_PREBUILT_ORIGIN = "https://github.com/linkease/istore-packages/releases/download/prebuilt/"
# Upstream moved QuickStart releases to its own repo in kenzok8/small-package
# bed39753 (2026-11-13, with the 0.17.1-rc20261028 bump): a current recipe
# points at istoreos/quickstart releases, one directory per version. The two
# origins serve different roles: the upstream origin is what a current recipe
# declares, the prebuilt origin is where the reviewed 0.13.0 bytes still live
# — istoreos has no v0.13.0 release. The hash pin, not the URL, decides which
# bytes are accepted.
QUICKSTART_UPSTREAM_ORIGIN = "https://github.com/istoreos/quickstart/releases/download/v$(PKG_VERSION)/"
QUICKSTART_ORIGINS = (QUICKSTART_UPSTREAM_ORIGIN, QUICKSTART_PREBUILT_ORIGIN)
QUICKSTART_SOURCE_NAME = "$(PKG_NAME)-binary-$(PKG_VERSION).tar.gz"
SECURITY_POLICY = HERE / "security" / "go-x509.json"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


DOWNLOAD_ORIGINS = ("https://raw.githubusercontent.com/", "https://go.dev/dl/",
                    "https://codeload.github.com/AdguardTeam/AdGuardHome/",
                    "https://github.com/AdguardTeam/AdGuardHome/releases/download/",
                    "https://deb.debian.org/debian/pool/main/c/ca-certificates/",
                    "https://sources.openwrt.org/")
# Debian occasionally supersedes the exact upload the reviewed recipe pins (a
# "+nmu1" revision replaces the plain filename). OpenWrt's official source
# mirror keeps the pinned bytes, and the recipe PKG_HASH still decides what is
# accepted, so the archive is fetched by name with an ordered fallback.
CA_ARCHIVE_ORIGINS = ("https://deb.debian.org/debian/pool/main/c/ca-certificates/",
                      "https://sources.openwrt.org/")


def download(url, limit=32 * 1024 * 1024):
    if not url.startswith(DOWNLOAD_ORIGINS):
        raise ValueError("unapproved component download origin")
    data = subprocess.check_output(["curl", "--fail", "--location", "--silent", "--show-error",
                                    "--retry", "2", "--retry-all-errors", "--connect-timeout", "15",
                                    "--max-time", "60", "--max-filesize", str(limit), url], timeout=200)
    if len(data) > limit:
        raise ValueError("component input exceeds size limit")
    return data


def fetch_ca_archive(date):
    """Fetch the reviewed CA upload, tolerating a Debian filename supersession."""
    name = "ca-certificates_" + str(date) + ".tar.xz"
    failures = []
    for origin in CA_ARCHIVE_ORIGINS:
        try:
            return download(origin + name)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            failures.append(origin + ": " + str(error))
    raise ValueError("reviewed CA source archive is unavailable: " + "; ".join(failures))


def api(path):
    return json.loads(subprocess.check_output(["gh", "api", "--cache", "10m", path], timeout=60))


def field(data, name):
    values = re.findall(r"^" + re.escape(name) + r":=([^\r\n]*)$", data, re.MULTILINE)
    if len(values) == 1:
        return values[0].strip()
    if not values:
        raise ValueError("missing/ambiguous component recipe field: " + name)
    # Multiple assignments are still ambiguous, with one narrow exception:
    # a trailing self-referential $(subst ...) re-assignment, e.g. upstream
    # quickstart/Makefile (kenzok8/small-package f56c587):
    #   PKG_VERSION:=0.17.1-rc20261028
    #   PKG_VERSION:=$(subst -rc,_rc,$(PKG_VERSION))
    # The first value stays the literal version; the later line only transforms
    # it in place and introduces no new literal. Two distinct literals, or any
    # other re-assignment, remain ambiguous. This does NOT relax the version
    # policy: version() still rejects the rc value returned here.
    first = values[0].strip()
    if "$(" + name + ")" in first:
        raise ValueError("missing/ambiguous component recipe field: " + name)
    subst = re.compile(r"\$\(\s*subst\s+[^,()]+?\s*,\s*[^,()]+?\s*,\s*\$\(\s*"
                       + re.escape(name) + r"\s*\)\s*\)")
    for extra in values[1:]:
        if not subst.fullmatch(extra.strip()):
            raise ValueError("missing/ambiguous component recipe field: " + name)
    return first


def version(value):
    if not re.fullmatch(r"\d+\.\d+\.\d+", value):
        raise ValueError("stable three-part release required: " + str(value))
    return tuple(map(int, value.split(".")))


def ca_version(data):
    release = field(data, "PKG_RELEASE")
    date = field(data, "PKG_VERSION")
    if not re.fullmatch(r"\d{8}", date) or not release.isdigit():
        raise ValueError("unsupported CA recipe version")
    return int(date), int(release)


def quickstart_archive_urls(version_text):
    """The two official locations a reviewed archive of this version may live at."""
    return (QUICKSTART_PREBUILT_ORIGIN + "quickstart-binary-" + version_text + ".tar.gz",
            "https://github.com/istoreos/quickstart/releases/download/v" + version_text
            + "/quickstart-binary-" + version_text + ".tar.gz")


def quickstart_source_url_for(archive_url, version_text):
    """PKG_SOURCE_URL value that fetches the given reviewed archive."""
    if archive_url == quickstart_archive_urls(version_text)[0]:
        return QUICKSTART_PREBUILT_ORIGIN
    if archive_url == quickstart_archive_urls(version_text)[1]:
        return QUICKSTART_UPSTREAM_ORIGIN
    raise ValueError("reviewed QuickStart archive has an unknown origin")


def quickstart_reviewed_archives():
    """Reviewed QuickStart prebuilt bytes; upstream bumps are not adopted implicitly.

    The prebuilt daemon embeds its own Go toolchain, so a recipe version bump can
    silently reintroduce an unpatched compiler. Only archives listed here, each
    tied to an exact reviewed binary exception, may reach the image.
    """
    policy = json.loads(SECURITY_POLICY.read_text())
    rows = policy.get("reviewed_prebuilt_archives")
    exceptions = {row["id"]: row for row in policy.get("legacy_prebuilt_exceptions", [])}
    if not isinstance(rows, list) or not rows:
        raise ValueError("reviewed QuickStart prebuilt archive list is required")
    reviewed, seen = [], set()
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {"version", "source_archive_url",
                                                     "source_archive_sha256", "security_exception_id", "reason"}):
            raise ValueError("invalid reviewed QuickStart prebuilt entry")
        release = version(row["version"])
        exception = exceptions.get(row["security_exception_id"])
        if row["source_archive_url"] not in quickstart_archive_urls(row["version"]) \
                or not SHA.fullmatch(row["source_archive_sha256"]) \
                or not isinstance(row["reason"], str) or not row["reason"].strip():
            raise ValueError("reviewed QuickStart prebuilt entry lacks an exact security exception")
        # A patched archive needs no exception: the image gate still verifies the
        # bytes. An unpatched one may only be pinned through an exact exception.
        # The exception must name the same archive URL as the entry itself.
        if row["security_exception_id"] is not None and (
                not isinstance(exception, dict) or exception.get("source_archive_url") != row["source_archive_url"]
                or exception.get("source_archive_sha256") != row["source_archive_sha256"]):
            raise ValueError("reviewed QuickStart prebuilt entry lacks an exact security exception")
        if release in seen:
            raise ValueError("duplicate reviewed QuickStart prebuilt version")
        seen.add(release)
        reviewed.append(row)
    return sorted(reviewed, key=lambda item: version(item["version"]))


def reviewed_quickstart_archive(locked_version):
    """Newest reviewed archive that is not newer than the locked upstream recipe."""
    eligible = [row for row in quickstart_reviewed_archives()
                if version(row["version"]) <= locked_version]
    if not eligible:
        raise ValueError("no reviewed QuickStart prebuilt covers the locked upstream version")
    return eligible[-1]


def quickstart_pin(value):
    """Expected reviewed archive for a resolved component set."""
    candidate = file_bytes(value["quickstart"]["files"], "Makefile").decode()
    return reviewed_quickstart_archive(version(field(candidate, "PKG_VERSION")))


def pin_quickstart_recipe(data, selected):
    """Bind the prepared recipe to reviewed bytes instead of every upstream bump."""
    if field(data, "PKG_SOURCE") != QUICKSTART_SOURCE_NAME:
        raise ValueError("QuickStart prebuilt filename layout changed; review the pin")
    if field(data, "PKG_SOURCE_URL") not in QUICKSTART_ORIGINS:
        raise ValueError("QuickStart must use an official prebuilt origin")
    locked_version = field(data, "PKG_VERSION")
    locked_hash = field(data, "PKG_HASH")
    status = "upstream-reviewed"
    if (locked_version, locked_hash) != (selected["version"], selected["source_archive_sha256"]):
        status = "reviewed-holdback"
        for name, target in (("PKG_VERSION", selected["version"]),
                             ("PKG_HASH", selected["source_archive_sha256"])):
            data = replace_field(data, name, target)
    # Bind the fetch location to the reviewed bytes too: upstream now points at
    # istoreos, but the reviewed 0.13.0 archive only exists at the linkease
    # prebuilt origin, so a pinned recipe left pointing at istoreos would 404.
    source_url = quickstart_source_url_for(selected["source_archive_url"], selected["version"])
    if field(data, "PKG_SOURCE_URL") != source_url:
        data = replace_field(data, "PKG_SOURCE_URL", source_url)
    return data, {"status": status, "version": selected["version"],
                  "source_archive_url": selected["source_archive_url"],
                  "source_archive_sha256": selected["source_archive_sha256"],
                  "security_exception_id": selected["security_exception_id"],
                  "upstream_version": locked_version,
                  "upstream_source_archive_sha256": locked_hash}


def package_files(repo, commit, path):
    """Fetch only regular package inputs and bind each to its Git blob ID."""
    if not COMMIT.fullmatch(commit):
        raise ValueError("full component commit required")
    rows = []
    def visit(directory):
        listing = api(f"repos/{repo}/contents/{directory}?ref={commit}")
        if not isinstance(listing, list):
            raise ValueError("component package directory missing")
        for row in listing:
            if row["type"] == "dir":
                visit(row["path"])
            elif row["type"] == "file":
                relative = PurePosixPath(row["path"]).relative_to(path).as_posix()
                blob_value = api(f"repos/{repo}/git/blobs/{row['sha']}")
                if blob_value.get("encoding") != "base64":
                    raise ValueError("unsupported component Git blob encoding")
                data = base64.b64decode("".join(blob_value["content"].splitlines()), validate=True)
                blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
                if row.get("sha") != blob:
                    raise ValueError("component Git blob mismatch")
                rows.append({"path": relative, "sha256": digest(data), "blob_sha1": blob,
                             "content": base64.b64encode(data).decode()})
            else:
                raise ValueError("nonregular component input")
        if len(rows) > 128:
            raise ValueError("unexpected component package size")
    visit(path)
    return sorted(rows, key=lambda row: row["path"])


def file_bytes(rows, name):
    matches = [row for row in rows if row["path"] == name]
    if len(matches) != 1:
        raise ValueError("required component input missing: " + name)
    return base64.b64decode(matches[0]["content"], validate=True)


def fingerprint(value):
    # Unrelated commits do not consume another firmware build. Byte changes,
    # package versions and downloaded source hashes do.
    identity = json.loads(json.dumps(value))
    identity.pop("fingerprint", None)
    for key in ("ca", "quickstart"):
        identity[key].pop("commit", None)
    identity["plugin_sources"] = plugin_sources.identity(identity["plugin_sources"])
    return digest(canonical(identity))


def validate(value):
    if (not isinstance(value, dict) or set(value) != {"schema_version", "ca", "go", "adguard", "quickstart", "plugin_sources", "fingerprint"}
            or value["schema_version"] != 1 or value.get("fingerprint") != fingerprint(value)):
        raise ValueError("component resolution fingerprint/schema mismatch")
    plugin_sources.validate(value["plugin_sources"])
    for key, repo, prefix in (("ca", CA_REPOSITORY, "package/system/ca-certificates"),
                              ("quickstart", QUICKSTART_REPOSITORY, "quickstart")):
        component = value[key]
        if (component.get("repository") != repo or component.get("path") != prefix
                or not COMMIT.fullmatch(str(component.get("commit")))
                or not isinstance(component.get("files"), list) or not component["files"]):
            raise ValueError("unapproved component source identity: " + key)
        seen = set()
        for row in component["files"]:
            name = row["path"]
            if (not isinstance(name, str) or name.startswith("/") or ".." in PurePosixPath(name).parts
                    or str(PurePosixPath(name)) != name or name in seen):
                raise ValueError("unsafe/duplicate component path")
            seen.add(name)
            data = base64.b64decode(row["content"], validate=True)
            if (digest(data) != row["sha256"] or
                    hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest() != row["blob_sha1"]):
                raise ValueError("component input content hash mismatch")
        recipe = file_bytes(component["files"], "Makefile").decode()
        if key == "ca" and ca_version(recipe) < CA_FLOOR:
            raise ValueError("resolved CA source is below the security floor")
        if not SHA.fullmatch(field(recipe, "PKG_HASH")):
            raise ValueError("component source archive SHA256 required")
        if key == "quickstart":
            version(field(recipe, "PKG_VERSION"))
            if field(recipe, "PKG_SOURCE_URL") not in QUICKSTART_ORIGINS:
                raise ValueError("QuickStart must use an official prebuilt origin")
            if field(recipe, "PKG_SOURCE") != QUICKSTART_SOURCE_NAME:
                raise ValueError("QuickStart prebuilt filename layout changed; review the pin")
    go = value["go"]
    if not isinstance(go, list) or len(go) != len(GO_FLOORS):
        raise ValueError("required Go release series missing")
    for row, (minor, minimum) in zip(go, sorted(GO_FLOORS.items())):
        match = re.fullmatch(r"go1\." + str(minor) + r"\.(\d+)", str(row.get("version")))
        if not match or int(match[1]) < minimum or not SHA.fullmatch(str(row.get("sha256"))):
            raise ValueError("official stable Go release is below the security floor")
    adguard = value["adguard"]
    if adguard is not None and (version(adguard["version"]) < ADGUARD_FLOOR or
            not COMMIT.fullmatch(str(adguard.get("commit"))) or
            any(not SHA.fullmatch(str(adguard.get(key))) for key in ("source_sha256", "frontend_sha256"))):
        raise ValueError("invalid official AdGuard stable release")
    return value


def load(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("regular component resolution required")
    return validate(json.loads(path.read_text()))


def resolve(previous_state=None):
    lock = json.loads(plugin_sources.LOCK.read_text())
    sources = plugin_sources.resolve(lock, (previous_state or {}).get("plugin_heads"))
    ca_commit = api(f"repos/{CA_REPOSITORY}/commits/master")["sha"]
    quick_commit = next(row["head_commit"] for row in sources
                        if row["repository"] == QUICKSTART_REPOSITORY)
    releases = json.loads(download("https://go.dev/dl/?mode=json&include=all"))
    go = []
    for minor, floor in sorted(GO_FLOORS.items()):
        available = [row for row in releases if row.get("stable") is True and
                     re.fullmatch(r"go1\." + str(minor) + r"\.\d+", str(row.get("version")))]
        selected = max(available, key=lambda row: version(row["version"].removeprefix("go")))
        source = [row for row in selected["files"] if row.get("kind") == "source" and
                  row.get("filename") == selected["version"] + ".src.tar.gz"]
        if len(source) != 1:
            raise ValueError("official Go source archive missing")
        go.append({"version": selected["version"], "sha256": source[0]["sha256"]})
    result = {"schema_version": 1, "plugin_sources": sources,
              "ca": {"repository": CA_REPOSITORY, "commit": ca_commit,
                     "path": "package/system/ca-certificates",
                     "files": package_files(CA_REPOSITORY, ca_commit, "package/system/ca-certificates")},
              "go": go,
              "adguard": None,
              "quickstart": {"repository": QUICKSTART_REPOSITORY, "commit": quick_commit, "path": "quickstart",
                             "files": package_files(QUICKSTART_REPOSITORY, quick_commit, "quickstart")}}
    result["fingerprint"] = fingerprint(result)
    return validate(result)


def replace_field(data, name, value):
    old = field(data, name)
    return data.replace(name + ":=" + old + "\n", name + ":=" + value + "\n")


def stage_download(root, filename, data, expected_sha256):
    root = Path(root)
    source = PurePosixPath(filename)
    if (root.is_symlink() or not root.is_dir() or source.is_absolute()
            or source.name != filename or filename in ("", ".", "..")
            or digest(data) != expected_sha256):
        raise ValueError("invalid verified OpenWrt download input")
    cache = root / "dl"
    if cache.is_symlink():
        raise ValueError("OpenWrt download cache symlink rejected")
    cache.mkdir(exist_ok=True)
    target = cache / filename
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise ValueError("OpenWrt download target is not a regular file")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=cache, prefix=".s20p-ca-", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_package(directory, rows):
    directory = Path(directory)
    # Only dedicated, disposable build source packages may be replaced.
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("regular prepared package directory required")
    for path in directory.rglob("*"):
        if path.is_symlink():
            raise ValueError("symlink inside component package")
    actual = {p.relative_to(directory).as_posix(): p for p in directory.rglob("*") if p.is_file()}
    expected = {row["path"] for row in rows}
    for name in set(actual) - expected:
        actual[name].unlink()
    for row in rows:
        dest = directory / row["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(base64.b64decode(row["content"], validate=True))
        dest.chmod(0o755 if row["path"].endswith(".init") else 0o644)


def snapshot_package(directory):
    directory = Path(directory)
    rows = []
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError("symlink in prepared component package")
        if path.is_file():
            data = path.read_bytes()
            rows.append({"path": path.relative_to(directory).as_posix(), "sha256": digest(data),
                         "content": base64.b64encode(data).decode(),
                         "blob_sha1": hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()})
    return rows


def quickstart_recipe(data):
    """Reapply the wrapper's storage policy after refreshing official inputs."""
    lines = data.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if re.match(r"^[ \t]*DEPENDS[ \t]*:=", line)]
    if len(starts) != 1:
        raise ValueError("QuickStart dependency layout changed; review the storage policy")
    index = starts[0]
    optional = r"[ \t]+\+(?:smartmontools-drivedb|smartmontools|mdadm|parted|e2fsprogs)(?=[ \t\\\r\n]|$)"
    while True:
        line = lines[index]
        lines[index] = re.sub(optional, "", line)
        if not line.rstrip("\r\n").endswith("\\"):
            break
        index += 1
        if index == len(lines):
            raise ValueError("Unterminated QuickStart dependency continuation")
    return "".join(lines)


def prepare(root, inputs, output, fixed_manifest=None):
    value = load(inputs)
    root, output = Path(root), Path(output)
    ca = root / "package/system/ca-certificates"
    original_ca = (ca / "Makefile").read_text()
    official_ca = file_bytes(value["ca"]["files"], "Makefile").decode()
    if ca_version(original_ca) <= ca_version(official_ca):
        write_package(ca, value["ca"]["files"])
    if ca_version((ca / "Makefile").read_text()) < CA_FLOOR:
        raise ValueError("prepared CA source is below the security floor")
    quick = root / "feeds/custom_feed/quickstart"
    before = (quick / "Makefile").read_text()
    candidate = file_bytes(value["quickstart"]["files"], "Makefile").decode()
    locked_version = version(field(candidate, "PKG_VERSION"))
    if version(field(before, "PKG_VERSION")) > locked_version:
        raise ValueError("prepared QuickStart is newer than the locked upstream recipe")
    # The prebuilt daemon carries its own Go toolchain, so an unreviewed upstream
    # bump is held back to the newest reviewed archive rather than built as-is.
    selected = reviewed_quickstart_archive(locked_version)
    if version(field(before, "PKG_VERSION")) <= locked_version:
        write_package(quick, value["quickstart"]["files"])
    recipe_path = quick / "Makefile"
    pinned, quickstart_state = pin_quickstart_recipe(recipe_path.read_text(), selected)
    recipe_path.write_text(quickstart_recipe(pinned))
    selected_adguard = value["adguard"]
    if selected_adguard is not None:
        adg = root / "feeds/custom_feed/adguardhome"
        recipe = (adg / "Makefile").read_text()
        current = version(field(recipe, "PKG_VERSION"))
        target = version(selected_adguard["version"])
        if current > target:
            raise ValueError("newer feed AdGuard version needs official stable release evidence; refusing downgrade")
        if field(recipe, "PKG_SOURCE_URL") != "https://codeload.github.com/AdguardTeam/AdGuardHome/tar.gz/v$(PKG_VERSION)?":
            raise ValueError("unexpected AdGuard source origin")
        for key, selected in (("PKG_VERSION", selected_adguard["version"]),
                              ("PKG_HASH", selected_adguard["source_sha256"]),
                              ("FRONTEND_HASH", selected_adguard["frontend_sha256"])):
            recipe = replace_field(recipe, key, selected)
        (adg / "Makefile").write_text(recipe)
        config = adg / "files/adguardhome.conf"
        config.write_text(config.read_text().replace("/var/lib/adguardhome", "/etc/adguardhome/work"))
        init = adg / "files/adguardhome.init"
        init.write_text(init.read_text().replace("work_dir:string:/var/lib/adguardhome", "work_dir:string:/etc/adguardhome/work"))
        keep = adg / "files/adguardhome.keep"
        keep.write_text("/etc/adguardhome/\n/etc/config/adguardhome\n")
        marker = "\t$(INSTALL_DIR) $(1)/etc/sysctl.d\n"
        addition = "\t$(INSTALL_DIR) $(1)/lib/upgrade/keep.d\n\t$(INSTALL_DATA) ./files/adguardhome.keep $(1)/lib/upgrade/keep.d/adguardhome\n\n"
        if recipe.count(marker) != 1:
            raise ValueError("AdGuard install recipe changed")
        (adg / "Makefile").write_text(recipe.replace(marker, addition + marker))
    import ca_security
    ca_date, _ = ca_version((ca / "Makefile").read_text())
    if fixed_manifest:
        import fixed_inputs
        fixed = fixed_inputs.load(fixed_manifest)
        if digest(Path(inputs).read_bytes()) != fixed["components"]["sha256"]:
            raise ValueError("prepared components differ from fixed source inputs")
        ca_archive = fixed_inputs.payload(Path(fixed_manifest).parent, fixed["ca_archive"])
        ca_recipe = (ca / "Makefile").read_text()
        if (field(ca_recipe, "PKG_NAME") != "ca-certificates"
                or field(ca_recipe, "PKG_SOURCE") != "$(PKG_NAME)_$(PKG_VERSION).tar.xz"):
            raise ValueError("unreviewed fixed CA download filename")
        stage_download(root, f"ca-certificates_{ca_date}.tar.xz", ca_archive, field(ca_recipe, "PKG_HASH"))
    else:
        ca_archive = fetch_ca_archive(ca_date)
    ca_report = ca_security.reproduce(ca, ca_archive)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"schema_version": 1, "status": "pass",
                                 "component_fingerprint": value["fingerprint"],
                                 "ca": ca_report, "ca_source_files": snapshot_package(ca),
                                 "ca_archive_base64": base64.b64encode(ca_archive).decode(),
                                 "quickstart": quickstart_state,
                                 "adguard_version": selected_adguard["version"] if selected_adguard else None},
                                indent=2, sort_keys=True) + "\n")
    return {"status": "pass", "fingerprint": value["fingerprint"],
            "ca_version": ca_report["version"], "quickstart": quickstart_state,
            "adguard_version": selected_adguard["version"] if selected_adguard else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    command = sub.add_parser("resolve")
    command.add_argument("--output", type=Path, required=True)
    command.add_argument("--previous-state", type=Path)
    command.add_argument("--wrapper-commit")
    command = sub.add_parser("prepare")
    command.add_argument("--source-root", type=Path, required=True)
    command.add_argument("--inputs", type=Path, required=True)
    command.add_argument("--output", type=Path, required=True)
    command.add_argument("--fixed-inputs", type=Path,
                         default=Path(os.environ["S20P_FIXED_INPUTS"]) if os.environ.get("S20P_FIXED_INPUTS") else None)
    args = parser.parse_args()
    try:
        if args.command == "resolve":
            previous = None
            if args.previous_state:
                import upstream_sync
                previous = upstream_sync.read_state(args.previous_state, args.wrapper_commit)
            result = resolve(previous)
            if args.output.exists():
                raise ValueError("component resolution output already exists")
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
            print(json.dumps({"fingerprint": result["fingerprint"], "status": "resolved"}))
        else:
            print(json.dumps(prepare(args.source_root, args.inputs, args.output,
                                     fixed_manifest=args.fixed_inputs), sort_keys=True))
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, "Component policy: " + str(error) + "\n")


if __name__ == "__main__":
    main()
