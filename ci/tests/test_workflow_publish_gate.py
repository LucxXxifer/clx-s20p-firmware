from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / ".github/workflows/s20p-daily.yml").read_text()


class WorkflowPublishGateTests(unittest.TestCase):
    def test_manual_dispatch_defaults_to_no_prerelease(self):
        self.assertRegex(
            WORKFLOW,
            re.compile(
                r"(?m)^      publish_prerelease:\n"
                r"        description: Publish a prerelease after a fully passing validation run\r?\n"
                r"        required: false\n"
                r"        default: false\n"
                r"        type: boolean$"
            ),
        )

    def test_rolling_release_needs_schedule_or_explicit_manual_approval(self):
        publish_job = WORKFLOW.split("  publish-rolling-a-prerelease:", 1)[1]
        match = re.search(r"(?m)^    if: (?P<condition>.+)$", publish_job)
        self.assertIsNotNone(match)
        self.assertIn("github.event_name == 'schedule'", match.group("condition"))
        self.assertIn("inputs.publish_prerelease", match.group("condition"))
        self.assertIn("github.event_name == 'workflow_dispatch'", match.group("condition"))
        self.assertIn("&& inputs.publish_prerelease", match.group("condition"))


if __name__ == "__main__":
    unittest.main()
