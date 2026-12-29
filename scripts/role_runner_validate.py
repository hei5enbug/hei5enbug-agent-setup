from __future__ import annotations

import argparse
from pathlib import Path

from plugin_toggles import model_problem

from role_runner_agents import accepts_add_dir, runner_for
from role_runner_config import (
    ADVISOR_AGENT, AGENT_TARGET, CAPABILITIES, REGISTRY, REVIEWER_MODELS, ROLES, SIMPLE_DESIGN, VALIDATION_ROLES,
    WORKER_AGENTS, WORKER_MODELS, UsageError,
)


def validate_images(args: argparse.Namespace, target: str) -> None:
    if not args.images:
        return
    if target != "reviewer" or args.resume is not None:
        raise UsageError("--image is allowed only for a fresh reviewer run")
    for image in args.images:
        if not Path(image).is_file():
            raise UsageError(f"Image file not found: {image}")


def validate(args: argparse.Namespace) -> None:
    target = args.role
    is_role = target in ROLES
    is_agent = target == AGENT_TARGET
    if not is_role and not is_agent and target not in CAPABILITIES:
        raise UsageError(
            f"Unknown target: {target}. Roles: {', '.join(ROLES)}. Capabilities: {', '.join(CAPABILITIES)}. Or agent."
        )
    validate_request(args, target)
    advisor = target == "advisor" or is_agent and args.name == ADVISOR_AGENT and args.host != "codex"
    if (args.author_family or args.hard) and target not in VALIDATION_ROLES:
        raise UsageError("--author-family and --hard are allowed only for challenger or qa")
    if args.main_is_opus and not advisor:
        raise UsageError("--main-is-opus is allowed only for advisor")
    if args.worker_cell and target != "implementation":
        raise UsageError("--worker-cell is allowed only for implementation")
    if args.last_fallback and not args.worker_cell:
        raise UsageError("--last-fallback is allowed only with --worker-cell")
    if args.last_fallback and args.fallback:
        raise UsageError("--last-fallback and --fallback are mutually exclusive: pass --fallback first, then --last-fallback once")
    if args.worker_cell and args.model:
        raise UsageError("--worker-cell selects the model; omit --model")
    if advisor and (args.mcp or args.add_dirs):
        raise UsageError("advisor runs without MCP or additional write paths")
    if args.add_dirs and not accepts_add_dir(target):
        raise UsageError("--add-dir is allowed only for the worker role, writing capabilities, and agent mode")
    validate_images(args, target)
    if args.timeout <= 0:
        raise UsageError("--timeout must be a positive number of seconds")
    if is_role and args.fallback and not advisor:
        raise UsageError("--fallback is allowed only for a capability or agent")
    if is_agent and not args.fallback:
        raise UsageError("agent mode needs --fallback: primaries run in-host as subagents")
    if args.name is not None and not is_agent:
        raise UsageError("--name is allowed only for agent mode")
    if is_agent and not args.name:
        raise UsageError("agent mode needs --name")
    if is_role and args.mcp:
        raise UsageError("--mcp is allowed only for a capability or agent")
    if args.qa_mcp is not None and target != "qa":
        raise UsageError("--qa-mcp is allowed only for the qa role")
    if is_role and args.instructions is not None:
        raise UsageError("--instructions is allowed only for a capability")
    if is_agent and args.instructions is not None:
        raise UsageError("--instructions is not allowed in agent mode: the agent's definition supplies it")
    if not is_role and not is_agent and args.instructions is None:
        raise UsageError("--instructions is required for a capability")
    if args.instructions is not None and not Path(args.instructions).is_file():
        raise UsageError(f"Instructions file not found: {args.instructions}")
    if args.resume is not None and not args.resume:
        raise UsageError("--resume must name a session id")
    validate_pairs(args)


def is_worker_choice(args: argparse.Namespace, target: str) -> bool:
    """Whether --model is the difficulty choice of a GPT worker run: one of the registry's worker models for a worker target."""
    if args.model not in WORKER_MODELS:
        return False
    return target in ("worker", "implementation") or (target == AGENT_TARGET and args.name in WORKER_AGENTS)


def premium(model: str) -> bool:
    return "astra" in model or "fable" in model


def validate_request(args: argparse.Namespace, target: str) -> None:
    """Check --model and --user-requested: only a user request opens --model to every target and any listed model."""
    if args.user_requested and args.model is None and args.effort is None:
        raise UsageError("--user-requested needs the --model or --effort the user named")
    if args.model is None:
        return
    if is_worker_choice(args, target) and not args.user_requested:
        return
    if target == "design" and not args.fallback and args.model in SIMPLE_DESIGN:
        return
    if target in VALIDATION_ROLES and getattr(args, "hard", False) and args.author_family != "gpt":
        if args.model == VALIDATION_ROLES[target]["hard"]["model"]:
            return
    terra = REGISTRY["pins"]["gpt-terra"]
    if premium(args.model) and not args.user_requested:
        raise UsageError(f"--model {args.model} requires --user-requested with the user's approval for this run")
    if target != "reviewer" and not args.user_requested:
        raise UsageError("--model is allowed only for the reviewer role, or with --user-requested for a model the user named")
    models = REVIEWER_MODELS
    if args.user_requested:
        models = (*models, REGISTRY["pins"]["gpt-astra"], REGISTRY["pins"]["gpt-astra-decision"])
        if target not in ("review", "reviewer") and not (
            target == AGENT_TARGET and args.name in ("reviewer", "hei5enbug-agent-setup:reviewer")
        ):
            models = (*models, terra)
    if args.user_requested:
        problem = model_problem(args.model, args.effort)
        if problem:
            raise UsageError(f"--model {args.model} is not available: {problem}; no fallback ran")
    elif args.model not in models:
        raise UsageError(f"--model must be one of: {', '.join(models)}")
    if target == "researcher" and runner_for(args.model) == "claude":
        raise UsageError(f"--model {args.model} cannot run the researcher role, which needs web search; no fallback ran")


def validate_pairs(args: argparse.Namespace) -> None:
    """Check every assignment and result pair before any child starts."""
    assignments, results = args.assignment, args.result
    if len(assignments) != len(results):
        raise UsageError("--assignment and --result must come in equal numbers")
    if len(assignments) > 1 and args.resume is not None:
        raise UsageError("--resume is allowed only with one assignment and result pair")
    resolved_results = [Path(result).resolve() for result in results]
    if len(set(resolved_results)) != len(resolved_results):
        raise UsageError("Every --result must name a different file")
    resolved_assignments = {Path(assignment).resolve() for assignment in assignments}
    if resolved_assignments & set(resolved_results):
        raise UsageError("--assignment and --result must name different files")
    for assignment in assignments:
        if not Path(assignment).is_file():
            raise UsageError(f"Assignment file not found: {assignment}")
    for result in results:
        path = Path(result)
        if path.is_dir() or not path.parent.is_dir():
            raise UsageError(f"Result must name a file in an existing directory: {result}")
