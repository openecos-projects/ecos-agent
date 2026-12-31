"""Compose a registry with explicitly approved handlers for each execution mode."""

import argparse
import os
from pathlib import Path

from ecos_agent.adapters.cloud.client import CloudClient
from ecos_agent.adapters.cloud.rest.tools import CloudTools
from ecos_agent.adapters.ecc_backend import comparisons, summaries
from ecos_agent.adapters.ecc_backend.area import area_estimate, pdk_inspect
from ecos_agent.adapters.ecc_backend.brief import bounded
from ecos_agent.adapters.ecc_backend.client import EccSubprocessRunner
from ecos_agent.adapters.ecc_backend.configure import project_configure
from ecos_agent.adapters.ecc_backend.measurement_errors import invalid_input
from ecos_agent.adapters.ecc_backend.mutate import LocalMutate
from ecos_agent.adapters.ecc_backend.read import LocalRead
from ecos_agent.adapters.ecc_backend.sweep import LocalSweep
from ecos_agent.adapters.ecc_backend.timing import timing_estimate
from ecos_agent.adapters.ecc_frontend.capabilities import bindings as frontend_bindings
from ecos_agent.adapters.ecc_frontend.client import FrontendCliProvider
from ecos_agent.adapters.rtl.fastcheck import fastcheck
from ecos_agent.contracts.catalog import profile
from ecos_agent.contracts.metadata import MCP_PROTOCOL_VERSIONS
from ecos_agent.core.capabilities import profiles
from ecos_agent.core.context import ExecutionContext
from ecos_agent.core.models import Arguments
from ecos_agent.core.ports import SessionProvider
from ecos_agent.knowledge.loader import load_playbooks
from ecos_agent.protocol.registry import Registry, ToolBinding, ToolHandler
from ecos_agent.runtime.discovery import discover_optional_tools, resolve_ecc_bin
from ecos_agent.security.output_budget import OutputBudgeter, json_text
from ecos_agent.security.policy import effective_policy
from ecos_agent.sessions.facade import LocalTune
from ecos_agent.sessions.standalone.summary import tune_summary


def _discover(
    args: argparse.Namespace,
    *,
    probe: bool = False,
    session_provider: SessionProvider | None = None,
):
    resources, prompts = load_playbooks()
    policy = effective_policy(
        args.policy,
        os.environ.get("ECOS_AGENT_MAX_POLICY", "workspace-write"),
        os.environ.get("ECOS_AGENT_TOKEN_POLICY", "workspace-write")
        if args.mode == "cloud"
        else "workspace-write",
    )
    budget = OutputBudgeter(args.max_output_bytes)
    optional: dict[str, str | None] = (
        discover_optional_tools()
        if args.mode == "local"
        else {
            "ecc_fe": None,
            "chipgeom_probe_cli": None,
        }
    )
    context = ExecutionContext(args.project, policy, budget.max_bytes, tuple(profiles(optional)))
    specs = [spec for group in context.profiles for spec in profile(group)]
    command = resolve_ecc_bin(args.ecc_bin) if args.mode == "local" else ()
    capabilities = {
        "protocol_versions": list(MCP_PROTOCOL_VERSIONS),
        "mode": args.mode,
        "policy": policy.name.lower().replace("_", "-"),
        "ecc_bin": list(command) if command else None,
        "optional_tools": optional,
        "tools": [spec.describe() for spec in specs],
        "playbooks": [{"uri": item.uri, "name": item.name} for item in resources],
    }
    if probe:
        return capabilities, None
    handlers: dict[str, ToolHandler]
    if args.mode == "cloud":
        cloud = CloudTools(CloudClient(args.cloud_url, os.environ.get(args.token_env, "")), policy)
        handlers = {
            "ecc_capabilities": cloud.capabilities,
            "ecc_list_projects": cloud.list_projects,
            "ecc_project_info": cloud.project_info,
            "ecc_workspace_status": cloud.workspace_status,
            "ecc_diagnose": cloud.diagnose,
            "ecc_read_report": cloud.read_report,
            "ecc_read_log": cloud.read_log,
            "ecc_param_list": cloud.param_list,
            "ecc_param_diff": cloud.param_diff,
            "ecc_mpc_validate": cloud.mpc_validate,
            "ecc_compare_workspaces": cloud.compare_workspaces,
            "ecc_candidate_create": cloud.candidate_create,
            "ecc_sweep_create": cloud.sweep_create,
            "ecc_sweep_compare": cloud.sweep_compare,
            "ecc_candidate_run": cloud.candidate_run,
            "ecc_job_status": cloud.job_status,
            "ecc_candidate_adopt": cloud.candidate_adopt,
            "ecc_param_apply": cloud.param_apply,
            "ecc_macro_manage": cloud.macro_manage,
            "ecc_file_list": cloud.file_list,
            "ecc_file_read": cloud.file_read,
            "ecc_file_patch": cloud.file_patch,
            "ecc_sim_run": cloud.sim_run,
            "ecc_waveform_inspect": cloud.waveform_inspect,
            "ecc_geometry_probe": cloud.geometry_probe,
            "ecc_fastcheck": cloud.fastcheck,
            "ecc_project_configure": cloud.project_configure,
            "ecc_tune_session": cloud.tune_session,
            "ecc_area_estimate": cloud.area_estimate,
            "ecc_pdk_inspect": cloud.pdk_inspect,
            "ecc_timing_estimate": cloud.timing_estimate,
        }
    else:
        reader = LocalRead(args.project, EccSubprocessRunner(command, Path.cwd()), optional)
        writer = LocalMutate(reader, policy)
        sweep = LocalSweep(writer)

        def measurement_project(arguments: Arguments):
            try:
                return reader.project(arguments)
            except (ValueError, OSError):
                raise invalid_input("Invalid or unreadable measurement project") from None

        def local_capabilities(_args: Arguments) -> object:
            if budget.fits_wire_budget(json_text(capabilities)):
                return capabilities
            # tools/list serves the full schemas independently of the tool output budget.
            compact = {
                **capabilities,
                "tools": [{"name": spec.name, "description": spec.description} for spec in specs],
            }
            if not budget.fits_wire_budget(json_text(compact)):
                # resources/list also publishes the playbook titles.
                compact["playbooks"] = [{"uri": item.uri} for item in resources]
            if not budget.fits_wire_budget(json_text(compact)):
                # Long executable paths can crowd out descriptions with both profiles enabled.
                compact["tools"] = [{"name": spec.name} for spec in specs]
            return compact

        sessions: SessionProvider = session_provider or LocalTune(writer)
        handlers = {
            "ecc_capabilities": local_capabilities,
            "ecc_list_projects": reader.list_projects,
            "ecc_project_info": reader.project_info,
            "ecc_workspace_status": bounded(reader.workspace_status, budget, summaries.status),
            "ecc_diagnose": bounded(reader.diagnose, budget, summaries.diagnosis),
            "ecc_read_report": bounded(reader.read_report, budget, summaries.report),
            "ecc_read_log": reader.read_log,
            "ecc_param_list": bounded(reader.param_list, budget, summaries.parameters),
            "ecc_param_diff": bounded(reader.param_diff, budget, summaries.parameters),
            "ecc_mpc_validate": reader.mpc_validate,
            "ecc_compare_workspaces": bounded(
                reader.compare_workspaces, budget, comparisons.comparison
            ),
            "ecc_candidate_create": bounded(writer.candidate_create, budget, summaries.creation),
            "ecc_sweep_create": bounded(sweep.sweep_create, budget, summaries.creation),
            "ecc_sweep_compare": bounded(sweep.sweep_compare, budget, comparisons.sweep),
            "ecc_candidate_run": bounded(writer.candidate_run, budget, summaries.run_result),
            "ecc_job_status": bounded(reader.workspace_status, budget, summaries.status),
            "ecc_candidate_adopt": writer.candidate_adopt,
            "ecc_param_apply": writer.param_apply,
            "ecc_macro_manage": writer.macro_manage,
            "ecc_file_list": reader.file_list,
            "ecc_file_read": reader.file_read,
            "ecc_file_patch": writer.file_patch,
            "ecc_sim_run": writer.sim_run,
            "ecc_waveform_inspect": reader.waveform_inspect,
            "ecc_geometry_probe": bounded(reader.geometry_probe, budget, summaries.geometry),
            "ecc_fastcheck": lambda a: fastcheck(reader.project(a), a),
            "ecc_project_configure": lambda a: project_configure(
                reader.project(a), reader.runner, a
            ),
            "ecc_tune_session": bounded(sessions.call, budget, tune_summary)
            if session_provider is None
            else sessions.call,
            "ecc_area_estimate": lambda a: area_estimate(
                measurement_project(a), reader.runner, a, budget
            ),
            "ecc_pdk_inspect": lambda a: pdk_inspect(reader.runner, a, budget),
            "ecc_timing_estimate": lambda a: timing_estimate(
                measurement_project(a), reader.runner, a, budget
            ),
        }
        if binary := optional["ecc_fe"]:
            handlers.update(
                frontend_bindings(FrontendCliProvider(context.project_root, reader.runner, binary))
            )
        if optional["chipgeom_probe_cli"]:
            handlers["ecc_geom_probe"] = bounded(reader.geom_probe, budget, summaries.geometry)
    if handlers.keys() != {spec.name for spec in specs}:
        raise ValueError("Contract and handler map disagree")
    bindings = [ToolBinding(spec, handlers[spec.name]) for spec in specs]
    return capabilities, Registry(bindings, resources, prompts, context.policy, budget)
