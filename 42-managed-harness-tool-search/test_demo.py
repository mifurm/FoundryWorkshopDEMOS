import io
import json
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch
import zipfile

import demo
from azure.ai.projects.models import PromptAgentDefinition, MicrosoftCopilotHarness, SkillReference, ToolSearchToolboxTool


class HarnessToolSearchTests(unittest.TestCase):
    def test_native_sdk_serialization(self):
        definition = PromptAgentDefinition(
            model="test", harness=MicrosoftCopilotHarness(), skills=[SkillReference(name="brief", version="1")],
        ).as_dict()
        demo.verify_definition(definition, "brief", "1")

    def test_default_runtime_is_rejected(self):
        with self.assertRaises(RuntimeError):
            demo.verify_definition({"skills": [{"name": "brief", "version": "1"}]}, "brief", "1")

    def test_wrong_skill_version_is_rejected(self):
        with self.assertRaises(RuntimeError):
            demo.verify_definition({"harness": {"type": "microsoft_copilot_preview"},
                                    "skills": [{"name": "brief", "version": "2"}]}, "brief", "1")

    def test_real_native_search_discriminator(self):
        self.assertEqual(ToolSearchToolboxTool().as_dict()["type"], "toolbox_search")

    def test_meta_tools_only(self):
        demo.verify_meta_tools({"tool_search", "call_tool"})

    def test_upfront_tool_dump_is_rejected(self):
        with self.assertRaises(RuntimeError):
            demo.verify_meta_tools({"tool_search", "call_tool", "learn.microsoft_docs_search"})

    def test_missing_meta_tool_is_rejected(self):
        with self.assertRaises(RuntimeError):
            demo.verify_meta_tools({"call_tool"})

    def test_native_skill_package(self):
        with zipfile.ZipFile(io.BytesIO(demo.skill_package("brief-123"))) as package:
            self.assertEqual(package.namelist(), ["SKILL.md"])
            text = package.read("SKILL.md").decode()
            self.assertIn("name: brief-123", text)
            self.assertIn("NATIVE-SKILL-42", text)

    def test_tool_discovery_nested_result(self):
        tool = demo.find_tool([{"tools": [{"name": "learn.microsoft_docs_search", "inputSchema": {}}]}])
        self.assertEqual(tool["name"], "learn.microsoft_docs_search")

    def test_unrelated_discovery_is_rejected(self):
        with self.assertRaises(RuntimeError):
            demo.find_tool([{"tools": [{"name": "delete_resource"}]}])

    def test_settings_root_contract(self):
        outputs = {k: {"value": v} for k, v in {
            "endpoint": "https://a.openai.azure.com", "projectEndpoint": "https://a.services.ai.azure.com/api/projects/p",
            "deployment": "model", "projectResourceId": "/subscriptions/s/resourceGroups/r/providers/p",
        }.items()}
        with patch.dict("os.environ", {}, clear=True), patch.object(Path, "exists", return_value=True), \
             patch.object(Path, "read_text", return_value=json.dumps({"subscription": "s", "resourceGroup": "r", "outputs": outputs})):
            self.assertEqual(demo.settings()["deployment"], "model")

    def test_no_native_skill_body_in_agent_instructions(self):
        source = Path(demo.__file__).read_text()
        self.assertNotIn("downloaded_instructions", source)
        self.assertNotIn('instructions=skill_package', source)


class ToolSearchCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_toolbox_is_deleted_if_the_first_checkpoint_fails(self):
        project = MagicMock()
        with patch("demo.save", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                await demo.toolbox_search(project, MagicMock(), "https://project.test", {})
        project.toolboxes.delete.assert_called_once()

    async def test_keep_resources_still_cleans_up_failed_toolbox(self):
        project = MagicMock()
        with patch("demo.save", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                await demo.toolbox_search(project, MagicMock(), "https://project.test", {},
                                          keep_resources=True)
        project.toolboxes.delete.assert_called_once()


class HarnessRetentionTests(unittest.TestCase):
    def run_harness(self, *, keep_resources, completed=True):
        project = MagicMock()
        project.beta.skills.create_from_files.return_value.version = "1"
        project.agents.get_version.return_value.as_dict.return_value = {
            "definition": {
                "harness": {"type": "microsoft_copilot_preview"},
                "skills": [],
            },
            "instance_identity": {"principal_id": "agent-principal"},
        }
        ai = project.get_openai_client.return_value.__enter__.return_value
        ai.conversations.create.return_value.id = "conversation-42"
        ai.responses.create.return_value.status = "completed" if completed else "failed"
        ai.responses.create.return_value.output_text = "NATIVE-SKILL-42"
        report = {}
        with patch("demo.verify_definition"), patch("demo.save"), \
                patch("demo.subprocess.run") as run:
            run.return_value.stdout = '{"id": "role-42"}'
            if completed:
                demo.managed_harness(project, {"deployment": "model", "projectResourceId": "project"},
                                     report, keep_resources=keep_resources)
            else:
                with self.assertRaisesRegex(RuntimeError, "did not demonstrate"):
                    demo.managed_harness(project, {"deployment": "model", "projectResourceId": "project"},
                                         report, keep_resources=keep_resources)
            role_calls = run.call_args_list
        return project, ai, report, role_calls

    def test_success_can_retain_all_harness_resources(self):
        project, ai, report, role_calls = self.run_harness(keep_resources=True)
        project.agents.delete.assert_not_called()
        project.beta.skills.delete.assert_not_called()
        ai.conversations.delete.assert_not_called()
        self.assertEqual(len(role_calls), 1)
        self.assertTrue(report["harness_retained"])
        self.assertEqual(report["conversation_id"], "conversation-42")

    def test_default_success_cleans_up(self):
        project, ai, report, role_calls = self.run_harness(keep_resources=False)
        project.agents.delete.assert_called_once()
        project.beta.skills.delete.assert_called_once()
        ai.conversations.delete.assert_called_once_with(conversation_id="conversation-42")
        self.assertEqual(role_calls[-1].args[0][3], "delete")
        self.assertNotIn("harness_retained", report)

    def test_keep_resources_cleans_up_failed_harness(self):
        project, ai, report, role_calls = self.run_harness(keep_resources=True, completed=False)
        project.agents.delete.assert_called_once()
        project.beta.skills.delete.assert_called_once()
        ai.conversations.delete.assert_called_once_with(conversation_id="conversation-42")
        self.assertEqual(role_calls[-1].args[0][3], "delete")
        self.assertNotIn("harness_retained", report)


if __name__ == "__main__":
    unittest.main()
