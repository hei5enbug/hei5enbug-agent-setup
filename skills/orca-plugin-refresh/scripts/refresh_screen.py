from __future__ import annotations

import re
import unicodedata
from typing import Sequence


CLAUDE_PLACEHOLDER = re.compile(r'^(Try ".*"|Message @[\w:.-]+…+)$')
CODEX_PLACEHOLDERS = {"Ask Codex to do anything", "Ask a follow-up question"}
CODEX_STARTING = "Waiting for startup"
SEPARATOR = re.compile(r"^\s*─{8,}\s*$")
TITLED_SEPARATOR = re.compile(r"^─{8,} \S.* ─+\s*$")
FILLED_SEPARATOR = re.compile(r"^─{0,7} \S.* ─+\s*$")
EMOJI_SELECTOR = "\ufe0f"
CODEX_FOOTER = re.compile(r"^\s{2}\S.* · ")
PROMPT_CHARACTERS = "$%#>❯➜»"
SPACED_PROMPT = re.compile(rf"[{re.escape(PROMPT_CHARACTERS)}](?=\s)")
GLYPH_PROMPT_END = re.compile("[\ue000-\uf8ff]$")
RIGHT_PROMPT_GAP = re.compile(r"\S {4,}\S")


def screen_host(lines: Sequence[str]) -> str | None:
    """The agent whose composer ends the screen, followed only by its indented footer."""
    def footer_only(rest: Sequence[str]) -> bool:
        return all(not line.strip() or line[:1].isspace() for line in rest)

    bounds = composer_bounds(lines)
    claude = bounds is not None and footer_only(lines[bounds[1] + 1:])
    prompts = [index for index, line in enumerate(lines) if line.strip().startswith("›")]
    codex = bool(prompts) and input_state("codex", lines) != "unknown" and footer_only(lines[prompts[-1] + 1:])
    return None if claude == codex else "claude" if claude else "codex"


def last_screen_line(lines: Sequence[str]) -> str:
    return next((line.rstrip("\r\n") for line in reversed(lines) if line.strip()), "")


def shell_prompt_empty(lines: Sequence[str]) -> bool:
    """True when the screen ends with a shell prompt and nothing typed after it, and no agent composer ends the screen."""
    return prompt_line_empty(last_screen_line(lines)) and screen_host(lines) is None


def screen_shape(lines: Sequence[str]) -> dict:
    """What the last non-blank screen line ends with, without its text."""
    ending = last_screen_line(lines).rstrip()[-1:]
    return {"ends_with": f"U+{ord(ending):04X}" if ending else None, "non_ascii_end": bool(ending) and not ending.isascii(),
            "prompt_character": any(char in last_screen_line(lines) for char in PROMPT_CHARACTERS), "agent_screen": screen_host(lines)}


def prompt_line_empty(line: str) -> bool:
    """Nothing but whitespace follows the first prompt character that is followed by whitespace. Without such a
    character the line is empty only when its single prompt character ends it; any other prompt character means
    typed text may follow a prompt that is not separated from it, so the line is not proven empty. A line with no
    prompt character is empty when a private-use prompt glyph, which typed text does not end with, ends it and no
    wide gap hides a right-side prompt."""
    spaced = SPACED_PROMPT.search(line)
    if spaced:
        return not line[spaced.end():].strip()
    stripped = line.rstrip()
    if stripped.endswith(tuple(PROMPT_CHARACTERS)):
        return sum(stripped.count(char) for char in PROMPT_CHARACTERS) == 1
    if any(char in stripped for char in PROMPT_CHARACTERS):
        return False
    return bool(GLYPH_PROMPT_END.search(stripped)) and not RIGHT_PROMPT_GAP.search(stripped.strip())


def opening_rule(line: str) -> bool:
    """Claude Code may print the session name at the end of the composer's top rule."""
    return bool(SEPARATOR.match(line) or TITLED_SEPARATOR.match(line))


def display_width(line: str) -> int:
    """The terminal columns the line fills: two for a wide character or one an emoji selector follows, none for a mark or
    a format character, and one for any other."""
    text = line.rstrip()
    return sum(0 if unicodedata.category(char) in ("Mn", "Me", "Cf")
               else 2 if following == EMOJI_SELECTOR or unicodedata.east_asian_width(char) in "WF" else 1
               for char, following in zip(text, text[1:] + " "))


def filled_rule(line: str, closing: str) -> bool:
    """A top rule whose session name leaves fewer than eight leading rule characters. Only a line exactly as wide as the
    composer's bottom rule counts, so a sentence that ends with a rule character does not."""
    return bool(FILLED_SEPARATOR.match(line)) and display_width(line) == display_width(closing)


def composer_bounds(lines: Sequence[str]) -> tuple[int, int] | None:
    """Find the composer, keeping indented draft rules inside its body."""
    for closing in range(len(lines) - 1, 0, -1):
        if not SEPARATOR.match(lines[closing]):
            continue
        bounds = None
        for opening in range(closing - 1, -1, -1):
            filled = filled_rule(lines[opening], lines[closing])
            if not filled and not opening_rule(lines[opening]):
                continue
            indented = lines[opening][:1].isspace() and not filled
            if closing - opening >= 2 and lines[opening + 1].strip().startswith("❯"):
                bounds = opening, closing
                # Prefer the enclosing composer over indented rules in its draft.
                if not indented:
                    break
            elif bounds is not None and not indented:
                break
        return bounds
    return None


def claude_composer_text(lines: Sequence[str]) -> str | None:
    """The text shown in the Claude Code composer, typed or a dim suggestion alike, or None without a composer."""
    bounds = composer_bounds(lines)
    if bounds is None:
        return None
    opening, closing = bounds
    body = [line.strip() for line in lines[opening + 1:closing]]
    return "\n".join([body[0][1:].strip(), *body[1:]]).strip()


def input_state(host: str, lines: Sequence[str]) -> str:
    """Return `empty`, `text`, or `unknown` for the composer line of an agent TUI screen."""
    if host == "claude":
        content = claude_composer_text(lines)
        if content is None:
            return "unknown"
        return "empty" if not content or CLAUDE_PLACEHOLDER.match(content) else "text"
    if any(CODEX_STARTING in line for line in lines[-8:]):
        return "unknown"
    for index in range(len(lines) - 1, -1, -1):
        stripped = lines[index].strip()
        if not stripped.startswith("›"):
            continue
        following = next((line for line in lines[index + 1:] if line.strip()), "")
        if not CODEX_FOOTER.match(following):
            return "unknown"
        content = stripped[1:].strip()
        return "empty" if not content or content in CODEX_PLACEHOLDERS else "text"
    return "unknown"


def codex_fresh(lines: Sequence[str]) -> bool:
    """A Codex session that never ran a turn has not loaded any instructions yet; its first turn loads the new ones."""
    banner = any("OpenAI Codex (v" in line for line in lines)
    conversation = any(line.strip().startswith("•") for line in lines)
    prompts = [line for line in lines if line.strip().startswith("›")]
    return banner and not conversation and len(prompts) <= 1 and input_state("codex", lines) != "text"


def codex_update_prompt(lines: Sequence[str]) -> bool:
    visible = "\n".join(lines[-16:])
    return all(label in visible for label in ("Update available", "Update now", "Skip"))
