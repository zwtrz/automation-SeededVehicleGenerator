"""Command-line access to the shared local job service."""

import argparse
import json
from pathlib import Path
import sys
from time import sleep

from . import native
from .beam_validation import validate_beamng_export
from .campaign_bridge import audit_sandbox_transfer
from .environment import TESTED_BUILD
from .generation_profiles import BASELINE_PROFILE, GENERATION_PROFILES, PLAYABLE_V3_PROFILE
from .jobs import JobError, JobService
from .styling import ACCESSORY_DENSITIES, ALL_STYLE_OPTIONS


def _show(result: dict) -> None:
    print(json.dumps(result, indent=2, ensure_ascii=True))


def _wait(service: JobService, starting: dict) -> dict:
    job_id = starting["job_id"]
    try:
        while True:
            value = service.status(job_id)
            if value["status"] not in {"queued", "running", "cancelling"}:
                return value
            sleep(0.35)
    except KeyboardInterrupt:
        service.cancel(job_id)
        return service.status(job_id)


def _antigravity_config(service: JobService, root: Path) -> dict:
    root = root.resolve()
    entry = root / "mcp_stdio.py"
    if not entry.is_file():
        raise JobError("entry_missing", "Run this command from the project checkout or pass --project.")
    path = root / ".agents/mcp_config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    config = json.loads(path.read_text("utf-8-sig")) if path.exists() else {}
    if not isinstance(config, dict) or not isinstance(config.setdefault("mcpServers", {}), dict):
        raise JobError("invalid_config", "The workspace MCP configuration has an incompatible structure.")
    server = {"command": str(Path(sys.executable).absolute()), "args": [str(entry)],
              "env": {"AUTOMATION_SEED_HOME": str(service.workspace)}}
    previous = config["mcpServers"].get("automation-seed")
    if previous and previous != server:
        raise JobError("server_exists", "The workspace already has a different automation-seed configuration.")
    config["mcpServers"]["automation-seed"] = server
    from .jobs import _atomic
    _atomic(path, (json.dumps(config, indent=2) + "\n").encode("utf-8"))
    return {"workspace_config": str(path), "server_name": "automation-seed"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("environment", "capabilities", "game-status", "catalog", "launch-automation"):
        commands.add_parser(name)
    commands.add_parser("native-queue", help="List hash-pinned .car jobs awaiting Automation; starts no game.")
    generation = commands.add_parser("generate")
    seed = generation.add_mutually_exclusive_group(required=True)
    seed.add_argument("--seed")
    seed.add_argument("--seed-file", type=Path)
    generation.add_argument("--export", action="store_true")
    generation.add_argument("--auto-launch", action="store_true")
    generation.add_argument("--runtime-validation", action="store_true",
                            help="Run isolated BeamNG after a successful native export.")
    generation.add_argument("--ordinary", action="store_true")
    generation.add_argument("--profile", choices=GENERATION_PROFILES)
    generation.add_argument("--style", choices=ALL_STYLE_OPTIONS, default=None,
                            help="Optional Playable V2 visual styling family (or 'cursed').")
    generation.add_argument("--steering-side", choices=("random", "lhd", "rhd"), default=None,
                            help="Optional Playable V2 steering side override.")
    generation.add_argument("--accessory-density", choices=ACCESSORY_DENSITIES, default=None,
                            help="Optional Playable V2 exterior accessory density.")
    generation.add_argument("--touring", action="store_true")
    generation.add_argument("--inspired", action="store_true")
    generation.add_argument("--inspired-refined", action="store_true",
                            help="Use Inspired V5 class, shape and power selection with Touring 2.")
    generation.add_argument("--power-tuning", choices=("flow-v3", "flow-v4", "flow-v5"),
                            help="Inspired V5 tuning revision. The default is flow-v3. Flow-v5 tests a matched exhaust package.")
    generation.add_argument("--brand-dna", action="store_true",
                            help="Opt in to deterministic fictional brand identity for a Playable job.")
    generation.add_argument("--manufacturer", default=None,
                            help="Optional Inspired manufacturer name (up to 64 characters).")
    generation.add_argument("--gearing", choices=("optimized", "realistic", "chaos"))
    generation.add_argument("--no-interior", action="store_true",
                            help="Disable Playable V2 procedural interior generation.")
    generation.add_argument("--no-morphs", action="store_true",
                            help="Disable Playable V2 body morphs.")
    generation.add_argument("--max-attempts", type=int, default=None,
                            help="Maximum candidate retry attempts for playable profiles (1..8).")
    for name in ("status", "report", "reveal", "cancel", "resume", "export", "validate", "reproduce"):
        command = commands.add_parser(name)
        command.add_argument("job_id")
        if name in {"resume", "export"}:
            command.add_argument("--auto-launch", action="store_true")
            command.add_argument("--runtime-validation", action="store_true", default=None,
                                 help="Request isolated BeamNG validation after export.")
        elif name == "validate":
            command.add_argument("--runtime-validation", action="store_true",
                                 help="Run isolated BeamNG after static ZIP validation.")
    setup = commands.add_parser("antigravity-config")
    setup.add_argument("--project", type=Path, default=Path.cwd())
    audit = commands.add_parser("campaign-audit", help="Inspect a bridged .car and the isolated Sandbox read-only.")
    audit.add_argument("car", type=Path)
    audit.add_argument("--zip", type=Path, help="Also check the supplied ZIP statically, without starting BeamNG.")
    args = parser.parse_args()
    service = JobService()
    actions = {"environment": service.environment, "capabilities": service.capabilities,
               "game-status": service.game_status, "catalog": service.catalog_metrics}
    try:
        if args.command == "native-queue":
            output = service.native_queue()
        elif args.command in actions:
            output = actions[args.command]()
        elif args.command == "campaign-audit":
            output = audit_sandbox_transfer(args.car, service.profile)
            if args.zip is not None:
                output["static_zip_validation"] = validate_beamng_export(args.zip).to_dict()
        elif args.command == "generate":
            seed_text = args.seed if args.seed_file is None else args.seed_file.read_bytes().decode("utf-8")
            if args.power_tuning and not args.inspired_refined:
                parser.error("--power-tuning requires --inspired-refined")
            if args.manufacturer is not None and not (args.inspired or args.inspired_refined):
                parser.error("--manufacturer is only available with --inspired or --inspired-refined")
            extended = (args.touring or args.inspired or args.inspired_refined or args.gearing
                        or args.brand_dna or args.manufacturer is not None)
            if extended and args.profile not in (None, "playable-v2", "playable-v3"):
                parser.error("Touring, Inspired and gearing require playable-v2 or playable-v3")
            args.profile = args.profile or (
                PLAYABLE_V3_PROFILE if args.inspired_refined
                else ("playable-v2" if extended else BASELINE_PROFILE)
            )
            gen_opts: dict = {}
            if args.touring or args.inspired or args.inspired_refined:
                gen_opts.update(assembly="touring-2", gearing="optimized")
            if args.inspired:
                gen_opts["input_mode"] = "inspired-v2"
            if args.inspired_refined:
                if args.inspired:
                    parser.error("Choose either --inspired or --inspired-refined, not both")
                gen_opts["input_mode"] = "inspired-v5"
                if args.power_tuning:
                    gen_opts["power_tuning_revision"] = args.power_tuning
            if args.inspired or args.inspired_refined:
                gen_opts["brand_dna_revision"] = "brand-dna-v3"
            elif args.brand_dna or args.manufacturer is not None:
                gen_opts["brand_dna_revision"] = "brand-dna-v3"
            if args.manufacturer is not None:
                gen_opts["manufacturer"] = args.manufacturer
            if args.gearing:
                gen_opts["gearing"] = args.gearing
            if args.style is not None:
                gen_opts["style_family"] = args.style
            if args.steering_side is not None:
                gen_opts["steering_side"] = args.steering_side
            if args.accessory_density is not None:
                gen_opts["accessory_density"] = args.accessory_density
            if args.no_interior:
                gen_opts["interior_enabled"] = False
            if args.no_morphs:
                gen_opts["morphs_enabled"] = False
            if args.max_attempts is not None:
                gen_opts["max_attempts"] = args.max_attempts
            output = _wait(
                service,
                service.start(
                    seed_text,
                    export=args.export,
                    auto_launch=args.auto_launch,
                    runtime_validation=args.runtime_validation,
                    edge_biased=not args.ordinary,
                    generation_profile=args.profile,
                    generation_options=gen_opts or None,
                ),
            )
        elif args.command == "antigravity-config":
            output = _antigravity_config(service, args.project)
        elif args.command == "launch-automation":
            installed = service.environment()["automation"]
            if not installed or installed["build_id"] != TESTED_BUILD or not installed["executable"]:
                raise JobError("unsupported_build", "The verified Automation build was not detected.")
            output = {"steam_launcher_pid": native.launch(service.profile, Path(installed["executable"])),
                      "profile": str(service.profile)}
        elif args.command == "report":
            output = service.report(args.job_id, reveal=False)
        elif args.command == "reveal":
            output = service.report(args.job_id, reveal=True)
        elif args.command == "resume":
            output = _wait(service, service.resume(
                args.job_id,
                auto_launch=True if args.auto_launch else None,
                runtime_validation=args.runtime_validation,
            ))
        elif args.command == "export":
            output = _wait(service, service.request_export(
                args.job_id,
                auto_launch=True if args.auto_launch else None,
                runtime_validation=args.runtime_validation,
            ))
        else:
            action = {"status": service.status, "cancel": service.cancel,
                      "validate": service.validate, "reproduce": service.reproduce}
            output = (service.validate(args.job_id, runtime=args.runtime_validation)
                      if args.command == "validate" else action[args.command](args.job_id))
            if args.command == "reproduce":
                output = _wait(service, output)
        _show(output)
    except (JobError, native.NativeError, OSError, ValueError) as error:
        _show({"error": {"code": getattr(error, "code", "local_error"), "message": str(error)}})
        raise SystemExit(1) from None
    if output.get("status") == "failed" or output.get("static_zip_validation", {}).get("valid") is False:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
