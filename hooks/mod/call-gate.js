import { claudeModelId, effortAllowed } from "./registry.js";

const ROLE_RUNNER = "scripts/role_runner.py";

function runnerCommand(root, agent, flags) {
  return `python3 ${root}/${ROLE_RUNNER} agent --name ${agent} ${flags} --user-requested --assignment <file> --result <file>`;
}

function modelDenial(registry, root, agent, model, pinned) {
  const resolved = claudeModelId(registry, model);
  const shown = resolved === undefined || resolved === model ? JSON.stringify(model) : `${JSON.stringify(model)} (${resolved})`;
  return (
    `hei5enbug-agent-setup denied model ${shown} for ${agent}: the user did not name it, and the mod would run ${agent} on ${pinned}, its pinned model, ` +
    `so it did not start the agent. Call again without a model or with ${pinned}; when the user did name that model, run ` +
    `${runnerCommand(root, agent, `--model ${resolved ?? model}`)}.`
  );
}

function aboveDenial(root, agent, asked, pinned) {
  return (
    `hei5enbug-agent-setup denied effort ${JSON.stringify(asked)} for ${agent}: the user did not name it, and the mod would run ${agent} at ${pinned}, its pinned effort, ` +
    `so it did not start the agent. Call again without an effort or with ${pinned} or lower; when the user did name that effort, run ` +
    `${runnerCommand(root, agent, `--effort ${asked}`)}.`
  );
}

function otherEffortDenial(agent, asked, named) {
  return (
    `hei5enbug-agent-setup denied effort ${JSON.stringify(asked)} for ${agent}: the user named ${named.join(" or ")}, and the agent starts only on a named effort, ` +
    `so it did not start the agent. Call again with ${named.length === 1 ? named[0] : "one of them"}.`
  );
}

function untakenDenial(agent, model, named) {
  return (
    `hei5enbug-agent-setup denied effort ${JSON.stringify(named)} for ${agent}: ${model} does not take the effort the user named, ` +
    `and the agent starts only on a named effort, so it did not start the agent. Report this to the user and ask for a model or effort that fits.`
  );
}

function omittedEffortDenial(agent, named) {
  return (
    `hei5enbug-agent-setup denied the call for ${agent}: the user named the efforts ${named.join(" and ")} and the call carries none, ` +
    `and the agent starts only on a named effort, so it did not start the agent. Call again with ${named.join(" or ")}.`
  );
}

// An effort the user named applies even when the call omits its own effort.
function namedEffortOmitted(registry, input, base) {
  const { agent, request } = input;
  if (request.efforts.length > 1) return { deny: omittedEffortDenial(agent, request.efforts) };
  const named = request.efforts[0];
  if (!effortAllowed(registry, base.model, named)) return { deny: untakenDenial(agent, base.model, named) };
  return { pin: { model: base.model, effort: named }, requested: true };
}

function knownEffort(registry, effort) {
  return typeof effort === "string" && (registry.efforts ?? []).includes(effort) ? effort : undefined;
}

function namedEffortRefused(registry, request, requested) {
  return requested !== undefined && request.models.includes(requested.model) && request.efforts.length === 1
    && !effortAllowed(registry, requested.model, request.efforts[0]);
}

function namedEffortPin(registry, input, base, asked) {
  const { agent, request } = input;
  if (!request.efforts.includes(asked)) return { deny: otherEffortDenial(agent, asked, request.efforts) };
  if (!effortAllowed(registry, base.model, asked)) return { deny: untakenDenial(agent, base.model, asked) };
  return { pin: { model: base.model, effort: asked }, requested: true };
}

// Decides the model and effort one Agent call starts on, or why it must not start.
// The mod never replaces a model or effort the call carries without saying so: a value the user did not name
// is accepted only when it is the pin (a lower effort is accepted too), and a value the user named must be
// honored exactly or the call is denied.
export function judgeCall(registry, input) {
  const { root, agent, declared, called, requested, request, model, effort, routedByPolicy } = input;
  const unnamedModel = typeof model === "string" && model.trim() !== "" && requested === undefined && !routedByPolicy
    && claudeModelId(registry, model) !== declared.primary.model;
  if (unnamedModel) return { deny: modelDenial(registry, root, agent, model, declared.primary.model) };
  if (namedEffortRefused(registry, request, requested)) return { deny: untakenDenial(agent, requested.model, request.efforts[0]) };
  const base = requested ?? called.pin ?? declared.primary;
  const asked = knownEffort(registry, effort);
  if (asked === undefined) {
    return request.efforts.length > 0 ? namedEffortOmitted(registry, input, base) : { pin: base, requested: requested !== undefined };
  }
  if (request.efforts.length > 0) return namedEffortPin(registry, input, base, asked);
  const efforts = registry.efforts ?? [];
  if (efforts.indexOf(asked) > efforts.indexOf(base.effort)) return { deny: aboveDenial(root, agent, asked, base.effort) };
  return { pin: base, requested: requested !== undefined };
}
