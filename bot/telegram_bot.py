"""Telegram bot — all commands."""

import json
import logging
import os
from datetime import date, datetime, time, timedelta

from dotenv import load_dotenv
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from ai.layer import (
    ask_claude, build_prompt, get_active_model, model_label,
    set_model_override, clear_model_override, get_override_alias, MODELS,
    get_usage_summary, USE_API,
)
from races.recorder import build_race_result, load_all_races, save_race
from config import (
    CONVERSATION_FILE,
    CURRENT_ANALYSIS,
    CURRENT_DIET,
    CURRENT_METRICS,
    CURRENT_PLAN,
    PENDING_PLAN,
    JOURNAL_FILE,
    PROFILE_FILE,
)
from garmin.sync import sync_activities
from metrics.calculator import calculate_metrics

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _typing(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await context.bot.send_chat_action(
        chat_id=update.effective_chat.id, action=ChatAction.TYPING
    )


async def _send_long(message, text: str) -> None:
    """Split responses that exceed Telegram's 4096 char limit."""
    for i in range(0, len(text), 4000):
        await message.reply_text(text[i : i + 4000])


def _load_profile() -> dict:
    if PROFILE_FILE.exists():
        return json.loads(PROFILE_FILE.read_text())
    return {}


def _next_a_race(profile: dict) -> dict | None:
    races = [
        r for r in profile.get("target_races", [])
        if r.get("priority") == "A" and r.get("date", "") >= str(date.today())
    ]
    return min(races, key=lambda r: r["date"]) if races else None


def _weeks_until(date_str: str) -> int:
    delta = datetime.strptime(date_str, "%Y-%m-%d").date() - date.today()
    return max(0, delta.days // 7)


def _history_append(role: str, content: str) -> None:
    """Append a message to the rolling conversation history."""
    entries = _history_load_raw()
    entries.append({"role": role, "content": content, "ts": datetime.now().isoformat()})
    CONVERSATION_FILE.write_text(json.dumps(entries[-20:], indent=2, ensure_ascii=False))


def _history_get(max_exchanges: int = 5, max_hours: int = 4) -> list[dict]:
    """Return recent exchanges within the time window."""
    cutoff = (datetime.now() - __import__("datetime").timedelta(hours=max_hours)).isoformat()
    recent = [e for e in _history_load_raw() if e.get("ts", "") >= cutoff]
    return recent[-(max_exchanges * 2):]


def _history_clear() -> None:
    CONVERSATION_FILE.write_text("[]")


def _history_load_raw() -> list[dict]:
    if not CONVERSATION_FILE.exists():
        return []
    try:
        return json.loads(CONVERSATION_FILE.read_text())
    except Exception:
        return []


def _friendly_error(e: Exception) -> str:
    msg = str(e)
    if "Argument list too long" in msg:
        return "El contexto es demasiado largo. Prueba /sync para refrescar los datos e inténtalo de nuevo."
    if "timed out" in msg.lower() or "timeout" in msg.lower() or "TimeoutExpired" in type(e).__name__:
        return "Claude tardó demasiado en responder (límite 3 min). Inténtalo de nuevo."
    if "empty response" in msg or "no output" in msg:
        return "Claude no devolvió respuesta. Inténtalo de nuevo en un momento."
    return f"Error: {msg}"


def _load_journal_recent(days: int = 14) -> list[dict]:
    if not JOURNAL_FILE.exists():
        return []
    entries = json.loads(JOURNAL_FILE.read_text())
    cutoff = str(date.today() - __import__("datetime").timedelta(days=days))
    return [e for e in entries if e.get("date", "") >= cutoff]


# ── Commands ──────────────────────────────────────────────────────────────────

async def cmd_sync(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text("Syncing last 6 months from Garmin Connect...")
    try:
        saved = sync_activities()
        calculate_metrics()
        _history_clear()
        msg = f"✓ Done. {len(saved)} new activities downloaded, metrics updated."
        if not saved:
            msg = "✓ Done. No new activities since last sync. Metrics refreshed."
        await update.message.reply_text(msg)
    except Exception as e:
        log.exception("sync failed")
        await update.message.reply_text(f"Sync failed: {e}")


async def cmd_estado(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not CURRENT_METRICS.exists():
        await update.message.reply_text("No metrics yet — run /sync first.")
        return
    try:
        await _typing(update, context)
        template = "status"
        prompt = build_prompt(template)
        await _send_long(update.message, ask_claude(prompt, model=get_active_model(template), label=template))
    except Exception as e:
        log.exception("estado failed")
        await update.message.reply_text(_friendly_error(e))


async def cmd_analizar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not CURRENT_METRICS.exists():
        await update.message.reply_text("No metrics yet — run /sync first.")
        return
    try:
        extra = {"journal_recent": _load_journal_recent()}
        if CURRENT_ANALYSIS.exists():
            await update.message.reply_text("Actualizando el análisis con los últimos entrenamientos... (puede tardar un momento)")
            extra["previous_analysis"] = CURRENT_ANALYSIS.read_text()
            template = "analysis_update"
        else:
            await update.message.reply_text("Analizando los últimos 6 meses... (puede tardar un momento)")
            template = "analysis"
        await _typing(update, context)
        prompt = build_prompt(template, extra=extra)
        result = ask_claude(prompt, model=get_active_model(template), label=template)
        CURRENT_ANALYSIS.write_text(result)
        await _send_long(update.message, result)
    except Exception as e:
        log.exception("analizar failed")
        await update.message.reply_text(_friendly_error(e))


async def cmd_resumen(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not CURRENT_METRICS.exists():
        await update.message.reply_text("No metrics yet — run /sync first.")
        return
    try:
        await update.message.reply_text("Generando resumen y predicciones...")
        await _typing(update, context)
        profile = _load_profile()
        next_race = _next_a_race(profile)
        extra = {"next_a_race": next_race}
        if next_race:
            extra["weeks_until_race"] = _weeks_until(next_race["date"])
        template = "summary"
        prompt = build_prompt(template, extra=extra)
        await _send_long(update.message, ask_claude(prompt, model=get_active_model(template), label=template))
    except Exception as e:
        log.exception("resumen failed")
        await update.message.reply_text(_friendly_error(e))


async def cmd_semana(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not CURRENT_METRICS.exists():
        await update.message.reply_text("No metrics yet — run /sync first.")
        return
    if not CURRENT_PLAN.exists() and not PENDING_PLAN.exists():
        await update.message.reply_text("No hay ningún plan activo. Genera uno con /plan.")
        return
    try:
        await update.message.reply_text("Preparando el plan de esta semana...")
        await _typing(update, context)
        profile = _load_profile()
        next_race = _next_a_race(profile)
        extra: dict = {}
        if next_race:
            extra["next_a_race"] = next_race
            extra["weeks_until_race"] = _weeks_until(next_race["date"])
        template = "weekly"
        prompt = build_prompt(template, extra=extra if extra else None)
        await _send_long(update.message, ask_claude(prompt, model=get_active_model(template), label=template))
    except Exception as e:
        log.exception("semana failed")
        await update.message.reply_text(_friendly_error(e))


async def cmd_hoy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not CURRENT_METRICS.exists():
        await update.message.reply_text("No metrics yet — run /sync first.")
        return
    try:
        await update.message.reply_text("Preparando tu entrenamiento de hoy...")
        await _typing(update, context)
        profile = _load_profile()
        next_race = _next_a_race(profile)
        extra: dict = {"journal_recent": _load_journal_recent(7)}
        if next_race:
            extra["next_a_race"] = next_race
            extra["weeks_until_race"] = _weeks_until(next_race["date"])
        template = "today"
        prompt = build_prompt(template, extra=extra)
        await _send_long(update.message, ask_claude(prompt, model=get_active_model(template), label=template))
    except Exception as e:
        log.exception("hoy failed")
        await update.message.reply_text(_friendly_error(e))


async def cmd_plan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Generate or update the long-term training plan.

    Usage:
      /plan                                        → new plan (or update if one exists)
      /plan quiero enfocarme más en la natación    → with extra instructions
    """
    profile = _load_profile()
    next_race = _next_a_race(profile)
    if not next_race:
        await update.message.reply_text(
            "No hay ninguna carrera A en tu calendario. "
            "Añade una con /nueva_carrera o edita data/profile.json."
        )
        return
    weeks = _weeks_until(next_race["date"])
    instructions = " ".join(context.args).strip() if context.args else ""
    has_plan = CURRENT_PLAN.exists() or PENDING_PLAN.exists()

    try:
        if has_plan:
            msg = f"Actualizando el plan para *{next_race['name']}* con los últimos entrenamientos ({weeks} semanas restantes)..."
            template = "plan_update"
        else:
            msg = f"Generando plan de temporada para *{next_race['name']}* ({weeks} semanas)..."
            template = "plan"
        if instructions:
            msg += f"\n_Instrucciones: {instructions}_"
        msg += "\nEsto puede tardar un poco."
        await update.message.reply_text(msg, parse_mode="Markdown")
        await _typing(update, context)
        extra = {
            "next_a_race":      next_race,
            "weeks_until_race": weeks,
            "today":            str(date.today()),
        }
        if instructions:
            extra["athlete_instructions"] = instructions
        prompt = build_prompt(template, extra=extra)
        plan_text = ask_claude(prompt, model=get_active_model(template), label=template)
        PENDING_PLAN.write_text(plan_text)
        _history_clear()
        _history_append("assistant", plan_text)
        await _send_long(update.message, plan_text)
        action = "actualizado" if has_plan else "generado"
        await update.message.reply_text(
            f"Plan {action} pero *aún no guardado*.\n"
            "Ajusta lo que quieras — puedes seguir hablando conmigo.\n"
            "Cuando estés conforme escribe /guardar\\_plan.",
            parse_mode="Markdown",
        )
    except Exception as e:
        log.exception("plan failed")
        await update.message.reply_text(_friendly_error(e))


async def cmd_guardar_plan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not PENDING_PLAN.exists():
        await update.message.reply_text("No hay ningún plan pendiente. Genera uno con /plan.")
        return
    import shutil
    shutil.copy(PENDING_PLAN, CURRENT_PLAN)
    PENDING_PLAN.unlink()
    await update.message.reply_text("✓ Plan guardado. Consúltalo cuando quieras con /ver_plan.")


async def cmd_ver_plan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if PENDING_PLAN.exists():
        await update.message.reply_text("_(Este plan está pendiente de guardar — escribe /guardar\\_plan cuando estés conforme)_", parse_mode="Markdown")
        await _send_long(update.message, PENDING_PLAN.read_text())
    elif CURRENT_PLAN.exists():
        await _send_long(update.message, CURRENT_PLAN.read_text())
    else:
        await update.message.reply_text("No hay ningún plan. Genera uno con /plan.")


async def cmd_dieta(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        await update.message.reply_text("Generando propuesta nutricional semanal...")
        await _typing(update, context)
        extra = {"journal_recent": _load_journal_recent(7)}
        template = "diet"
        prompt = build_prompt(template, extra=extra)
        diet_text = ask_claude(prompt, model=get_active_model(template), label=template)
        CURRENT_DIET.write_text(diet_text)
        _history_clear()
        _history_append("assistant", diet_text)
        await _send_long(update.message, diet_text)
        await update.message.reply_text(
            "Dieta guardada. Consúltala con /ver_dieta.\n"
            "_Puedes seguir hablando conmigo para ajustarla._",
            parse_mode="Markdown",
        )
    except Exception as e:
        log.exception("dieta failed")
        await update.message.reply_text(_friendly_error(e))


async def cmd_ver_dieta(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not CURRENT_DIET.exists():
        await update.message.reply_text("No hay ninguna dieta guardada. Genera una con /dieta.")
        return
    await _send_long(update.message, CURRENT_DIET.read_text())


async def cmd_alerta(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not CURRENT_METRICS.exists():
        await update.message.reply_text("No metrics yet — run /sync first.")
        return
    try:
        await _typing(update, context)
        template = "overtraining"
        prompt = build_prompt(template)
        await _send_long(update.message, ask_claude(prompt, model=get_active_model(template), label=template))
    except Exception as e:
        log.exception("alerta failed")
        await update.message.reply_text(_friendly_error(e))


async def cmd_nota(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = " ".join(context.args) if context.args else ""
    if not text:
        await update.message.reply_text("Usage: /nota <your note>\nExample: /nota Piernas muy pesadas, dormí mal")
        return

    entries = json.loads(JOURNAL_FILE.read_text()) if JOURNAL_FILE.exists() else []
    entries.append({"date": str(date.today()), "note": text})
    JOURNAL_FILE.write_text(json.dumps(entries, indent=2, ensure_ascii=False))
    await update.message.reply_text(f"✓ Nota guardada: \"{text}\"")


async def cmd_carreras(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    profile = _load_profile()
    races = sorted(profile.get("target_races", []), key=lambda r: r.get("date", ""))
    if not races:
        await update.message.reply_text(
            "No hay carreras en tu calendario.\nAñade una con /nueva_carrera"
        )
        return

    today = str(date.today())
    lines = ["*Carreras programadas:*\n"]
    for r in races:
        weeks = _weeks_until(r["date"])
        status = f"{weeks}w left" if r["date"] >= today else "✓ completada"
        priority_label = {"A": "🔴 A", "B": "🟡 B", "C": "⚪ C"}.get(r.get("priority", ""), r.get("priority", ""))
        lines.append(
            f"{priority_label} *{r['name']}*\n"
            f"   📅 {r['date']} ({r.get('distance', '?')}) — {status}"
        )

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_nueva_carrera(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Usage: /nueva_carrera nombre|fecha|distancia|prioridad
    Example: /nueva_carrera Triatlón Sprint|2026-09-15|sprint|B
    """
    raw = " ".join(context.args) if context.args else ""
    parts = [p.strip() for p in raw.split("|")]

    if len(parts) != 4:
        await update.message.reply_text(
            "Formato: /nueva_carrera nombre|fecha|distancia|prioridad\n\n"
            "Ejemplo:\n/nueva_carrera Triatlón Sprint Santander|2026-09-15|sprint|B\n\n"
            "Distancias: sprint, olimpico, media, iron\n"
            "Prioridades: A (objetivo), B (importante), C (entrenamiento)"
        )
        return

    name, race_date, distance, priority = parts

    try:
        datetime.strptime(race_date, "%Y-%m-%d")
    except ValueError:
        await update.message.reply_text("Fecha inválida. Usa el formato YYYY-MM-DD, ej: 2026-09-15")
        return

    if priority.upper() not in ("A", "B", "C"):
        await update.message.reply_text("Prioridad debe ser A, B o C.")
        return

    profile = _load_profile()
    profile.setdefault("target_races", []).append({
        "name":     name,
        "date":     race_date,
        "distance": distance.lower(),
        "priority": priority.upper(),
        "goal_time": None,
        "notes":    "",
    })
    PROFILE_FILE.write_text(json.dumps(profile, indent=2, ensure_ascii=False))
    await update.message.reply_text(
        f"✓ Carrera añadida:\n*{name}* — {race_date} ({distance}) — Prioridad {priority.upper()}",
        parse_mode="Markdown",
    )


async def cmd_registrar_carrera(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log a past race result.

    Usage: /registrar_carrera nombre|fecha|distancia|tiempo [|pos_general] [|pos_categoria] [|notas]
    Example: /registrar_carrera 10K Parque|2026-05-10|10k|42:30|45|8|Me faltó fondo en el km 8
    """
    raw = " ".join(context.args) if context.args else ""
    parts = [p.strip() for p in raw.split("|")]

    if len(parts) < 4:
        await update.message.reply_text(
            "Formato:\n"
            "/registrar\\_carrera nombre|fecha|distancia|tiempo\\[|pos\\_general\\]\\[|pos\\_categoria\\]\\[|notas\\]\n\n"
            "Ejemplo:\n"
            "/registrar\\_carrera 10K Parque|2026-05-10|10k|42:30|45|8|Me faltó fondo al final\n\n"
            "Distancias: 5k, 10k, media\\_maraton, maraton, sprint, olimpico, medio, iron",
            parse_mode="Markdown",
        )
        return

    name, race_date, distance, total_time = parts[0], parts[1], parts[2], parts[3]
    pos_overall  = int(parts[4]) if len(parts) > 4 and parts[4].isdigit() else None
    pos_category = int(parts[5]) if len(parts) > 5 and parts[5].isdigit() else None
    notes        = parts[6] if len(parts) > 6 else ""

    try:
        datetime.strptime(race_date, "%Y-%m-%d")
    except ValueError:
        await update.message.reply_text("Fecha inválida. Usa YYYY-MM-DD, ej: 2026-05-10")
        return

    race = build_race_result(
        name=name,
        date=race_date,
        distance=distance.lower(),
        total_time=total_time,
        position_overall=pos_overall,
        position_category=pos_category,
        notes=notes,
        source="manual",
    )
    save_race(race)
    await update.message.reply_text(
        f"✓ Resultado guardado:\n"
        f"*{name}* — {race_date} — {total_time}"
        + (f" — Pos. {pos_overall}" if pos_overall else ""),
        parse_mode="Markdown",
    )


async def cmd_resultados(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    races = load_all_races()
    if not races:
        await update.message.reply_text(
            "No hay resultados de carreras guardados.\n"
            "Añade uno con /registrar\\_carrera o haz /sync si tienes carreras marcadas en Garmin.",
            parse_mode="Markdown",
        )
        return

    lines = ["*Historial de resultados:*\n"]
    for r in races:
        res = r.get("result", {})
        time  = res.get("total_time", "?")
        pos   = f" — Pos. {res['position_overall']}" if res.get("position_overall") else ""
        src   = " _(Garmin)_" if r.get("source") == "garmin" else ""
        lines.append(f"🏅 *{r['name']}*{src}\n   📅 {r['date']} ({r.get('distance','?')}) — {time}{pos}")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_uso(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show token usage and estimated cost: today, last 24h, and all-time."""
    if not USE_API:
        await update.message.reply_text(
            "⚠️ Estás en modo POC (`claude --print`) — no se registra consumo de tokens porque el CLI "
            "no lo reporta.\nActiva `USE_API=true` (y /modelo) para ver estadísticas de uso.",
            parse_mode="Markdown",
        )
        return

    now         = datetime.now()
    today_start = datetime.combine(date.today(), time.min)
    last_24h    = get_usage_summary(now - timedelta(hours=24))
    today       = get_usage_summary(today_start)
    all_time    = get_usage_summary(datetime.min)

    def section(title: str, summary: dict) -> list[str]:
        t = summary["totals"]
        out = [f"*{title}*", f"  {t['calls']} llamadas — {t['input_tokens']:,} in / {t['output_tokens']:,} out — *${t['cost_usd']:.2f}*"]
        for model_id, m in sorted(summary["by_model"].items(), key=lambda kv: -kv[1]["cost_usd"]):
            out.append(f"    • {model_label(model_id)}: {m['calls']}x — ${m['cost_usd']:.2f}")
        return out

    lines = ["*💰 Consumo de tokens (Anthropic API):*\n"]
    lines += section("Hoy", today)
    lines.append("")
    lines += section("Últimas 24h", last_24h)
    lines.append("")
    lines += section("Total histórico", all_time)

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_modelo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show or change which Claude model answers each command.

    Usage:
      /modelo            → show current mode and available models
      /modelo opus5      → force Opus 5.5 for every command
      /modelo sonnet5    → force Sonnet 5.5 for every command
      /modelo haiku      → force Haiku 4.5 for every command
      /modelo auto       → back to automatic routing per command
    """
    arg = (context.args[0].strip().lower() if context.args else "")

    if not arg:
        current = get_override_alias()
        lines = ["*Modelos disponibles:*\n"]
        seen_ids = set()
        for alias, model_id in MODELS.items():
            if model_id in seen_ids:
                continue
            seen_ids.add(model_id)
            lines.append(f"`{alias}` — {model_label(model_id)}")
        lines.append("")
        if current:
            lines.append(f"Modo actual: fijado en `{current}` ({model_label(MODELS[current])})")
        else:
            lines.append("Modo actual: *automático* (cada comando usa el modelo más adecuado)")
        lines.append("\nUso: /modelo <alias>  o  /modelo auto")
        if not os.getenv("USE_API", "false").lower() == "true":
            lines.append("\n⚠️ Estás en modo POC (`claude --print`) — el modelo lo decide tu sesión de Claude Code, no este ajuste. Activa `USE_API=true` para que /modelo tenga efecto.")
        await update.message.reply_text("\n".join(lines), parse_mode="Markdown")
        return

    if arg == "auto":
        clear_model_override()
        await update.message.reply_text("✓ Modo automático activado — cada comando usa el modelo más adecuado.")
        return

    if arg not in MODELS:
        await update.message.reply_text(
            f"Modelo desconocido: `{arg}`.\nUsa /modelo para ver la lista de alias disponibles.",
            parse_mode="Markdown",
        )
        return

    set_model_override(arg)
    await update.message.reply_text(
        f"✓ Modelo fijado: `{arg}` ({model_label(MODELS[arg])}) para todos los comandos.\n"
        "Escribe /modelo auto para volver al routing automático.",
        parse_mode="Markdown",
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "*Comandos disponibles:*\n\n"
        "📡 /sync — Descargar últimos 6 meses de Garmin\n"
        "⚡ /estado — Check rápido de forma actual\n"
        "🔍 /analizar — Análisis profundo (actualiza el anterior con datos nuevos)\n"
        "📊 /resumen — Resumen + predicciones de tiempos\n\n"
        "📅 /semana — Plan de entrenamiento de esta semana\n"
        "🏋 /hoy — Entrenamiento de hoy, bien explicado\n\n"
        "🗓 /plan — Generar o actualizar el plan de temporada\n"
        "💾 /guardar\\_plan — Guardar el plan cuando estés conforme\n"
        "📋 /ver\\_plan — Ver el plan (guardado o pendiente)\n\n"
        "🥗 /dieta — Propuesta nutricional semanal\n"
        "🍽 /ver\\_dieta — Ver la dieta guardada\n\n"
        "🚨 /alerta — Comprobar riesgo de sobreentrenamiento\n\n"
        "🏁 /carreras — Carreras futuras del calendario\n"
        "➕ /nueva\\_carrera — Añadir carrera futura\n"
        "🏅 /resultados — Historial de resultados\n"
        "✍️ /registrar\\_carrera — Guardar resultado de una carrera\n\n"
        "📝 /nota <texto> — Sensación post-entreno\n\n"
        "🧠 /modelo — Ver o cambiar el modelo de IA (auto/haiku/sonnet5/opus5)\n"
        "💰 /uso — Consumo de tokens y coste estimado (hoy/24h/total)\n\n"
        "💬 *Chat libre* — Cualquier pregunta con contexto completo"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def handle_free_chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_text = update.message.text
    try:
        _history_append("user", user_text)
        await _typing(update, context)
        extra = {
            "user_message":   user_text,
            "journal_recent": _load_journal_recent(7),
        }
        profile = _load_profile()
        next_race = _next_a_race(profile)
        if next_race:
            extra["next_a_race"] = next_race
            extra["weeks_until_race"] = _weeks_until(next_race["date"])

        history  = _history_get(max_exchanges=5, max_hours=4)
        template = "chat"
        prompt   = build_prompt(template, extra=extra, history=history)
        response = ask_claude(prompt, model=get_active_model(template), label=template)
        _history_append("assistant", response)
        await _send_long(update.message, response)
    except Exception as e:
        log.exception("free chat failed")
        await update.message.reply_text(_friendly_error(e))


# ── Global error handler ─────────────────────────────────────────────────────

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Unhandled exception in handler", exc_info=context.error)
    if isinstance(update, Update) and update.message:
        await update.message.reply_text(
            "Ha ocurrido un error inesperado. Inténtalo de nuevo o usa /sync para refrescar los datos."
        )


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN not set in .env")

    app = Application.builder().token(token).build()

    app.add_handler(CommandHandler("sync",          cmd_sync))
    app.add_handler(CommandHandler("estado",        cmd_estado))
    app.add_handler(CommandHandler("analizar",      cmd_analizar))
    app.add_handler(CommandHandler("resumen",       cmd_resumen))
    app.add_handler(CommandHandler("semana",        cmd_semana))
    app.add_handler(CommandHandler("hoy",           cmd_hoy))
    app.add_handler(CommandHandler("plan",          cmd_plan))
    app.add_handler(CommandHandler("guardar_plan",  cmd_guardar_plan))
    app.add_handler(CommandHandler("ver_plan",      cmd_ver_plan))
    app.add_handler(CommandHandler("dieta",         cmd_dieta))
    app.add_handler(CommandHandler("ver_dieta",     cmd_ver_dieta))
    app.add_handler(CommandHandler("alerta",        cmd_alerta))
    app.add_handler(CommandHandler("nota",          cmd_nota))
    app.add_handler(CommandHandler("modelo",        cmd_modelo))
    app.add_handler(CommandHandler("uso",           cmd_uso))
    app.add_handler(CommandHandler("carreras",          cmd_carreras))
    app.add_handler(CommandHandler("nueva_carrera",     cmd_nueva_carrera))
    app.add_handler(CommandHandler("resultados",        cmd_resultados))
    app.add_handler(CommandHandler("registrar_carrera", cmd_registrar_carrera))
    app.add_handler(CommandHandler("help",              cmd_help))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_free_chat))
    app.add_error_handler(error_handler)

    log.info("Bot started. Polling...")
    app.run_polling()


if __name__ == "__main__":
    main()
