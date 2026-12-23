import { registerAgentGuard, registerRolePinning, rolePrompt } from "./agents.js";
import { registerWorkBoard } from "./board.js";
import { recordComposer, registerComposer } from "./composer.js";
import { registerGpt } from "./gpt.js";
import { registerSecretRedaction } from "./redact.js";
import { registerRiskHighlight } from "./risk.js";
import { registerZshGuard } from "./zsh.js";

const OFF_VALUES = new Set(["false", "0", "off", "no"]);

export function enabled(value) {
  if (value === undefined || value === null || value === true) return true;
  if (value === false || value === 0) return false;
  return !OFF_VALUES.has(String(value).trim().toLowerCase());
}

export function register(on, options) {
  const settings = options ?? {};
  if (enabled(settings.agent_guard)) registerAgentGuard(on);
  const rolePinning = enabled(settings.role_pinning);
  if (rolePinning) registerRolePinning(on, settings);
  registerGpt(on);
  registerComposer(on);
  on("prompt.submit", async ($, e, next) => {
    const result = await (rolePinning ? rolePrompt($, e, next) : next(e));
    await recordComposer($, null, true);
    return result;
  }).catch(async ($, e, next) => {
    const result = await next(e);
    await recordComposer($, null, true);
    return result;
  });
  registerZshGuard(on);
  if (enabled(settings.risk_highlight)) registerRiskHighlight(on);
  if (enabled(settings.work_board)) registerWorkBoard(on);
  if (enabled(settings.secret_redaction)) registerSecretRedaction(on);
}
