"""Exercise the stdio subprocess with an actual MCP SDK client."""

from contextlib import asynccontextmanager
from datetime import timedelta
import asyncio
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


@asynccontextmanager
async def _session():
    src = Path(__file__).resolve().parents[1] / "src"
    with tempfile.TemporaryDirectory() as workspace:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "automation_seed.server"],
            cwd=workspace,
            env={"AUTOMATION_SEED_HOME": workspace, "PYTHONPATH": str(src)},
        )
        with (Path(workspace) / "server.log").open("w+", encoding="utf-8") as log:
            try:
                async with stdio_client(params, errlog=log) as (read, write):
                    async with ClientSession(
                        read, write, read_timeout_seconds=timedelta(seconds=15)
                    ) as session:
                        yield session
            except Exception as error:
                log.seek(0)
                stderr = log.read()
                if stderr:
                    error.add_note(stderr)
                raise


class MCPStdioTests(unittest.IsolatedAsyncioTestCase):
    async def wait_for_offline_job(self, session, job_id):
        async with asyncio.timeout(30):
            while True:
                response = await session.call_tool("get_generation_status", {"job_id": job_id})
                self.assertFalse(response.isError)
                status = response.structuredContent
                if status["status"] not in {"queued", "running"}:
                    self.assertEqual(status["status"], "complete", status)
                    self.assertEqual(status["phase"], "serialized")
                    self.assertTrue(Path(status["vehicle_file"]).is_file())
                    return status
                await asyncio.sleep(0.1)

    async def test_handshake_tool_discovery_and_environment(self):
        async with _session() as session:
            identity = await session.initialize()
            self.assertEqual(identity.serverInfo.name, "Automation Seed")
            discovery = await session.list_tools()
            tools = {tool.name: tool for tool in discovery.tools}
            self.assertEqual(set(tools), {
                "get_environment", "get_capabilities", "get_game_status", "get_asset_catalog",
                "generate_vehicle", "get_generation_status", "cancel_generation",
                "get_generation_report", "export_vehicle", "validate_vehicle", "reveal_vehicle",
                "reproduce_vehicle",
            })
            generation = tools["generate_vehicle"].inputSchema
            self.assertEqual(generation["required"], ["seed"])
            self.assertEqual(generation["properties"]["seed"]["type"], "string")
            self.assertTrue(generation["properties"]["edge_biased"]["default"])
            self.assertFalse(generation["properties"]["export"]["default"])
            self.assertFalse(generation["properties"]["auto_launch"]["default"])
            self.assertFalse(generation["properties"]["runtime_validation"]["default"])
            export_fields = tools["export_vehicle"].inputSchema["properties"]
            self.assertIn("auto_launch", export_fields)
            self.assertIsNone(export_fields["auto_launch"]["default"])
            self.assertIn("runtime_validation", export_fields)
            self.assertIsNone(export_fields["runtime_validation"]["default"])
            self.assertIn("runtime_validation", tools["validate_vehicle"].inputSchema["properties"])
            report_fields = tools["get_generation_report"].inputSchema["properties"]
            self.assertEqual(set(report_fields), {"job_id"})

            environment = await session.call_tool("get_environment")
            self.assertFalse(environment.isError)
            self.assertIsInstance(environment.structuredContent, dict)
            self.assertIn("automation", environment.structuredContent)
            capabilities = await session.call_tool("get_capabilities")
            self.assertFalse(capabilities.isError)
            self.assertTrue(capabilities.structuredContent)
            self.assertIn("auto_launch_automation", capabilities.structuredContent)
            self.assertIn("static_beamng_validation", capabilities.structuredContent)
            self.assertIn("beamng_runtime", capabilities.structuredContent)

    async def test_invalid_job_returns_structured_tool_error(self):
        async with _session() as session:
            await session.initialize()
            unknown = await session.call_tool(
                "get_generation_status", {"job_id": "0" * 32}
            )
            self.assertTrue(unknown.isError)
            error = unknown.structuredContent["error"]
            self.assertIsInstance(error["code"], str)
            self.assertTrue(error["message"])

            malformed = await session.call_tool("generate_vehicle", {"seed": 123})
            self.assertTrue(malformed.isError)

    async def test_offline_job_keeps_design_blind_and_reproduces_fingerprint(self):
        async with _session() as session:
            await session.initialize()
            capabilities = await session.call_tool("get_capabilities")
            if capabilities.structuredContent["generation"] != "available":
                self.skipTest("Offline generation requires the supported installed Automation build.")

            seed = ' \t{"Unicode":"☃ 🚙"}\n../seed&whoami '
            created = await session.call_tool("generate_vehicle", {"seed": seed})
            self.assertFalse(created.isError, created.content)
            job_id = created.structuredContent["job_id"]
            first = await self.wait_for_offline_job(session, job_id)

            blind = await session.call_tool("get_generation_report", {"job_id": job_id})
            self.assertFalse(blind.isError, blind.content)
            self.assertNotIn("design", blind.structuredContent)
            self.assertNotIn("seed", blind.structuredContent)
            self.assertNotIn("repairs", blind.structuredContent)
            self.assertEqual(blind.structuredContent["stage_summary"]["offline_generation"], "complete")
            self.assertEqual(blind.structuredContent["runtime_validation_status"], "not_requested")
            self.assertEqual(blind.structuredContent["repair_summary"]["count"], 0)
            self.assertTrue(blind.structuredContent["blind_mode"]["design_hidden"])
            reveal = await session.call_tool("reveal_vehicle", {"job_id": job_id})
            self.assertFalse(reveal.isError, reveal.content)
            self.assertFalse(reveal.structuredContent["blind_mode"]["design_hidden"])
            self.assertEqual(
                reveal.structuredContent["design"]["seed_sha256"],
                hashlib.sha256(seed.encode("utf-8")).hexdigest(),
            )

            reproduced = await session.call_tool("reproduce_vehicle", {"job_id": job_id})
            self.assertFalse(reproduced.isError, reproduced.content)
            second_job_id = reproduced.structuredContent["job_id"]
            self.assertNotEqual(second_job_id, job_id)
            second = await self.wait_for_offline_job(session, second_job_id)
            self.assertEqual(first["fingerprint"], second["fingerprint"])
