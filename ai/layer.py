"""AI layer — the only file that knows how AI is called.

POC:        uses `claude --print` (no API key needed, model fixed by CLI session)
Production: swap _call_claude_api() and set USE_API=true in .env

Model selection (API mode only):
  - Each command routes automatically to the best model for the task.
  - /modelo <alias> in Telegram overrides for all commands until reset.
  - /modelo auto restores automatic routing.
"""

import json
import os
import subprocess
from datetime import date as _date
from datetime import datetime

from config import (
    CURRENT_METRICS, CURRENT_PLAN, PENDING_PLAN,
    PROFILE_FILE, PROMPTS_DIR, MODEL_OVERRIDE_FILE, USAGE_LOG_FILE,
)
from races.recorder import load_all_races

USE_API = os.getenv("USE_API", "false").lower() == "true"

_DAY_NAMES    = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_DAY_NAMES_ES = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]

# ── Model catalog ─────────────────────────────────────────────────────────────

MODELS: dict[str, str] = {
    # Haiku — fastest, cheapest; good for quick checks
    "haiku":   "claude-haiku-4-5-20251001",
    # Sonnet 5.5 — balanced intelligence + speed; default for most commands
    "sonnet5": "claude-sonnet-5-5",
    "sonnet":  "claude-sonnet-5-5",
    # Opus 5.5 — deepest reasoning; for analysis and plan generation
    "opus5":   "claude-opus-5-5",
    "opus55":  "claude-opus-5-5",
    "opus":    "claude-opus-5-5",
    # Fable 5.1 — narrative / creative (experimental)
    "fable":   "claude-fable-5-1",
}

# Canonical alias shown to the user for each model ID
_MODEL_LABELS: dict[str, str] = {
    "claude-haiku-4-5-20251001": "Haiku 4.5",
    "claude-sonnet-5-5":         "Sonnet 5.5",
    "claude-opus-5-5":           "Opus 5.5",
    "claude-fable-5-1":          "Fable 5.1",
}

# USD per 1M tokens: (input, output)
PRICING: dict[str, tuple[float, float]] = {
    "claude-haiku-4-5-20251001": (1.00, 5.00),
    "claude-sonnet-5-5":         (2.00, 10.00),
    "claude-opus-5-5":           (4.00, 20.00),
    "claude-fable-5-1":          (10.00, 50.00),
}

# Automatic routing: template name → model alias
_CMD_ROUTING: dict[str, str] = {
    "status":          "haiku",    # quick 5-line check
    "overtraining":    "haiku",    # simple fatigue detection
    "weekly":          "sonnet5",  # weekly plan from existing plan
    "today":           "sonnet5",  # daily workout detail
    "summary":         "sonnet5",  # fitness summary + predictions
    "diet":            "sonnet5",  # weekly nutrition plan
    "chat":            "sonnet5",  # free conversation
    "analysis":        "opus5",    # deep 6-month analysis
    "analysis_update": "opus5",    # incremental analysis update
    "plan":            "opus5",    # full season plan generation
    "plan_update":     "opus5",    # plan update with recent training
}
_DEFAULT_MODEL_ALIAS = "sonnet5"


def get_active_model(template_name: str) -> str:
    """Return the model ID to use: override if set, else routing, else default."""
    if MODEL_OVERRIDE_FILE.exists():
        alias = MODEL_OVERRIDE_FILE.read_text().strip()
        if alias in MODELS:
            return MODELS[alias]
    alias = _CMD_ROUTING.get(template_name, _DEFAULT_MODEL_ALIAS)
    return MODELS[alias]


def set_model_override(alias: str) -> None:
    MODEL_OVERRIDE_FILE.write_text(alias)


def clear_model_override() -> None:
    if MODEL_OVERRIDE_FILE.exists():
        MODEL_OVERRIDE_FILE.unlink()


def get_override_alias() -> str | None:
    """Return the current override alias, or None if in auto mode."""
    if not MODEL_OVERRIDE_FILE.exists():
        return None
    alias = MODEL_OVERRIDE_FILE.read_text().strip()
    return alias if alias in MODELS else None


def model_label(model_id: str) -> str:
    return _MODEL_LABELS.get(model_id, model_id)


def _log_usage(model: str, input_tokens: int, output_tokens: int, label: str | None) -> None:
    entry = {
        "ts":             datetime.now().isoformat(),
        "model":          model,
        "input_tokens":   input_tokens,
        "output_tokens":  output_tokens,
        "command":        label,
    }
    with USAGE_LOG_FILE.open("a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def get_usage_summary(since: datetime) -> dict:
    """Aggregate logged token usage (and estimated cost) since the given datetime."""
    totals   = {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "calls": 0}
    by_model: dict[str, dict] = {}

    if not USAGE_LOG_FILE.exists():
        return {"totals": totals, "by_model": by_model}

    for line in USAGE_LOG_FILE.read_text().splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
            ts = datetime.fromisoformat(entry["ts"])
        except Exception:
            continue
        if ts < since:
            continue

        model = entry["model"]
        in_tok, out_tok = entry["input_tokens"], entry["output_tokens"]
        price_in, price_out = PRICING.get(model, (0.0, 0.0))
        cost = (in_tok / 1_000_000) * price_in + (out_tok / 1_000_000) * price_out

        totals["input_tokens"]  += in_tok
        totals["output_tokens"] += out_tok
        totals["cost_usd"]      += cost
        totals["calls"]         += 1

        m = by_model.setdefault(model, {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "calls": 0})
        m["input_tokens"]  += in_tok
        m["output_tokens"] += out_tok
        m["cost_usd"]      += cost
        m["calls"]         += 1

    return {"totals": totals, "by_model": by_model}


# ── Public API ────────────────────────────────────────────────────────────────

def ask_claude(prompt: str, model: str | None = None, label: str | None = None) -> str:
    """Send a prompt to Claude and return the response string.

    model: a model ID string (from MODELS dict). Ignored in POC/CLI mode.
    label: command name, logged alongside token usage for the /uso breakdown.
    """
    if USE_API:
        return _call_claude_api(prompt, model=model, label=label)
    return _call_claude_print(prompt)


def build_prompt(
    template_name: str,
    extra: dict | None = None,
    history: list[dict] | None = None,
) -> str:
    """Compose a prompt: date + template + metrics + profile + plan + races + history + extra."""
    today     = _date.today()
    day_en    = _DAY_NAMES[today.weekday()]
    day_es    = _DAY_NAMES_ES[today.weekday()]
    date_line = (
        f"[FECHA ACTUAL: {day_es} {today.day} de {_month_es(today.month)} de {today.year} "
        f"({day_en} {today.isoformat()})]"
    )

    parts = [date_line, (PROMPTS_DIR / f"{template_name}.txt").read_text()]

    if CURRENT_METRICS.exists():
        parts.append(f"\n## Training metrics\n{CURRENT_METRICS.read_text()}")

    if PROFILE_FILE.exists():
        parts.append(f"\n## Athlete profile\n{PROFILE_FILE.read_text()}")

    plan_file = PENDING_PLAN if PENDING_PLAN.exists() else CURRENT_PLAN
    if plan_file.exists():
        label = "Training plan (pending approval)" if PENDING_PLAN.exists() else "Current training plan"
        parts.append(f"\n## {label}\n{plan_file.read_text()}")

    all_races = load_all_races()
    if all_races:
        parts.append(
            f"\n## Race history (all results, most recent first)\n"
            f"{json.dumps(all_races, indent=2, ensure_ascii=False)}"
        )

    if history:
        lines = []
        for msg in history:
            role    = "Usuario" if msg["role"] == "user" else "Asistente"
            content = msg["content"][:600]
            lines.append(f"[{role}]: {content}")
        parts.append(f"\n## Conversación reciente\n" + "\n".join(lines))

    if extra:
        parts.append(f"\n## Additional context\n{json.dumps(extra, indent=2, ensure_ascii=False)}")

    return "\n".join(parts)


def _month_es(m: int) -> str:
    return ["enero","febrero","marzo","abril","mayo","junio",
            "julio","agosto","septiembre","octubre","noviembre","diciembre"][m - 1]


# ── POC implementation ────────────────────────────────────────────────────────

def _call_claude_print(prompt: str) -> str:
    result = subprocess.run(
        ["claude", "--print"],
        input=prompt,
        capture_output=True,
        text=True,
        timeout=300,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "claude returned no output")
    output = result.stdout.strip()
    if not output:
        raise RuntimeError("claude returned an empty response")
    return output


# ── Production implementation ─────────────────────────────────────────────────

def _call_claude_api(prompt: str, model: str | None = None, label: str | None = None) -> str:
    import anthropic
    client         = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
    resolved_model = model or MODELS[_DEFAULT_MODEL_ALIAS]
    response = client.messages.create(
        model=resolved_model,
        max_tokens=4096,
        messages=[{"role": "user", "content": prompt}],
    )
    _log_usage(resolved_model, response.usage.input_tokens, response.usage.output_tokens, label)
    return response.content[0].text
