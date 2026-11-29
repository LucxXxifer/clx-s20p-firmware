"""Exercise AxonHub Go toolchain selection from update.sh post-install."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
UPDATE = ROOT / "wrt_core/update.sh"

STUB = """#!/bin/sh
printf '%s\\n' "$@" > "$S20P_STUB_ARGS"
exit "${S20P_STUB_STATUS:-0}"
"""
RUN_POST_INSTALL = (
    'source <(sed \'$d\' "$0"); '
    'verify_custom_feed_installed_paths() { :; }; '
    'docker_stack_patches_enabled() { return 1; }; '
    'fix_quectel_cm() { :; }; '
    'stage_post_install_package_fixes'
)


class GoRequirementHookTests(unittest.TestCase):
    def run_post_install(self, status=0, capture=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            build = root / "action_build"
            recipe = build / "feeds/custom_feed/axonhub/Makefile"
            recipe.parent.mkdir(parents=True)
            recipe.write_text("PKG_BUILD_DEPENDS:=golang/host\n")
            lang = build / "feeds/packages/lang/golang"
            (lang / "golang1.26").mkdir(parents=True)
            (lang / "golang1.27").mkdir()
            stub_bin = root / "bin"
            stub_bin.mkdir()
            stub = stub_bin / "python3"
            stub.write_text(STUB)
            stub.chmod(0o755)
            base = root / "wrt_core"
            base.mkdir()
            env = {**os.environ, "PATH": str(stub_bin) + os.pathsep + os.environ["PATH"],
                   "BUILD_DIR": str(build), "BASE_PATH": str(base),
                   "S20P_CI_DIR": str(ROOT / "ci"), "S20P_STUB_ARGS": str(root / "args.txt"),
                   "S20P_STUB_STATUS": str(status)}
            if capture:
                env["S20P_CAPTURE_DIR"] = str(root / "capture")
            result = subprocess.run(["bash", "-c",
                RUN_POST_INSTALL, str(UPDATE), "unused", "main", str(build), "none"],
                env=env, capture_output=True, text=True)
            args = [line for line in (root / "args.txt").read_text().splitlines() if line] \
                if (root / "args.txt").exists() else []
            return result, args

    def test_post_install_selects_axonhub_toolchain_from_build_tree(self):
        result, args = self.run_post_install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(args, result.stdout + result.stderr)
        self.assertTrue(args[0].endswith("ci/go_requirement.py"), args[0])
        self.assertEqual(args[1], "select")
        self.assertIn("--package", args)
        self.assertEqual(args[args.index("--package") + 1], "axonhub")
        feed = args[args.index("--feed") + 1]
        self.assertTrue(feed.endswith("action_build/feeds/custom_feed"), feed)
        self.assertTrue(args[args.index("--lang") + 1].endswith(
            "action_build/feeds/packages/lang/golang"))
        self.assertNotIn("--evidence", args)

    def test_post_install_passes_evidence_path_when_capture_is_enabled(self):
        result, args = self.run_post_install(capture=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(args, result.stdout + result.stderr)
        evidence = args[args.index("--evidence") + 1]
        self.assertTrue(evidence.endswith("capture/provenance/go-requirement.json"), evidence)

    def test_post_install_stops_when_go_requirement_cannot_be_selected(self):
        result, _ = self.run_post_install(status=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("axonhub", result.stderr)


if __name__ == "__main__":
    unittest.main()
