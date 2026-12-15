"""Local MCP control surface for the standalone generation service."""

import asyncio
from collections.abc import Callable
import json
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from .jobs import JobError, JobService
from .generation_profiles import BASELINE_PROFILE


_READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
_LOCAL_CHANGE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)


def _invoke(operation: Callable[..., dict], *args: Any, **kwargs: Any) -> CallToolResult:
    error = False
    try:
        data = operation(*args, **kwargs)
    except JobError as problem:
        error = True
        data = {"error": {"code": problem.code, "message": problem.message}}
    except ValueError as problem:
        error = True
        data = {"error": {"code": "invalid_argument", "message": str(problem)}}
    return CallToolResult(
        structuredContent=data,
        content=[TextContent(type="text", text=json.dumps(data))],
        isError=error,
    )


def create_server(service: JobService) -> FastMCP:
    server = FastMCP(
        "Automation Seed",
        instructions=(
            "Generate local mystery vehicles from opaque text seeds. Send the exact seed string "
            "to generate_vehicle, then poll get_generation_status with the returned job ID. "
            "Use reveal_vehicle only when the user explicitly asks to see the design. "
            "Use get_capabilities to check which stages are available in this installation."
        ),
    )

    @server.tool(annotations=_READ_ONLY)
    def get_environment() -> CallToolResult:
        """Discover local game installations, build versions, and workspace information."""
        return _invoke(service.environment)

    @server.tool(annotations=_READ_ONLY)
    def get_capabilities() -> CallToolResult:
        """Report which generation, export, and validation stages the local service supports."""
        return _invoke(service.capabilities)

    @server.tool(annotations=_READ_ONLY)
    def get_game_status() -> CallToolResult:
        """Check readiness of the local games and isolated Automation session."""
        return _invoke(service.game_status)

    @server.tool(annotations=_READ_ONLY)
    def get_asset_catalog() -> CallToolResult:
        """Return metrics for the generator's current component catalog."""
        return _invoke(service.catalog_metrics)

    @server.tool(annotations=_LOCAL_CHANGE)
    def generate_vehicle(
        seed: str, edge_biased: bool = True, export: bool = False, auto_launch: bool = False,
        runtime_validation: bool = False, generation_profile: str = BASELINE_PROFILE,
        generation_options: dict[str, Any] | None = None,
    ) -> CallToolResult:
        """Queue a blind job using the exact UTF-8 seed string, including an empty string."""
        return _invoke(
            service.start, seed, edge_biased=edge_biased, export=export, auto_launch=auto_launch,
            runtime_validation=runtime_validation, generation_profile=generation_profile,
            generation_options=generation_options,
        )

    @server.tool(annotations=_READ_ONLY)
    def get_generation_status(job_id: str) -> CallToolResult:
        """Poll the progress and status of a generation job."""
        return _invoke(service.status, job_id)

    @server.tool(annotations=_LOCAL_CHANGE)
    def cancel_generation(job_id: str) -> CallToolResult:
        """Request cancellation for a generation job."""
        return _invoke(service.cancel, job_id)

    @server.tool(annotations=_READ_ONLY)
    def get_generation_report(job_id: str) -> CallToolResult:
        """Read stage outcomes, repairs, failures, and validation availability while keeping the design hidden."""
        return _invoke(service.report, job_id, reveal=False)

    @server.tool(annotations=_LOCAL_CHANGE)
    def export_vehicle(job_id: str, auto_launch: bool | None = None,
                       runtime_validation: bool | None = None) -> CallToolResult:
        """Request native export and optionally validate the result in isolated BeamNG.drive."""
        return _invoke(service.request_export, job_id, auto_launch=auto_launch,
                       runtime_validation=runtime_validation)

    @server.tool(annotations=_LOCAL_CHANGE)
    async def validate_vehicle(job_id: str, runtime_validation: bool = False) -> CallToolResult:
        """Run static checks and optionally launch isolated BeamNG.drive for runtime validation."""
        return await asyncio.to_thread(_invoke, service.validate, job_id, runtime=runtime_validation)

    @server.tool(annotations=_READ_ONLY)
    def reveal_vehicle(job_id: str) -> CallToolResult:
        """Explicitly reveal the generated design and its available evidence."""
        return _invoke(service.report, job_id, reveal=True)

    @server.tool(annotations=_LOCAL_CHANGE)
    def reproduce_vehicle(job_id: str) -> CallToolResult:
        """Attempt to regenerate a job using its recorded seed and generation settings."""
        return _invoke(service.reproduce, job_id)

    return server


def main() -> None:
    create_server(JobService()).run(transport="stdio")


if __name__ == "__main__":
    main()
