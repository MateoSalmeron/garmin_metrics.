"""Telegram bot — all commands."""

import json
import logging
import os
from datetime import date, datetime, timedelta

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

from ai.layer import ask_claude, build_prompt
from races.recorder import build_race_result, load_all_races, save_race
from config import UserPaths, get_user_paths
from users import load_user
from garmin.sync import sync_activities
from metrics.calculator import calculate_metrics

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)


# ── User context ──────────────────────────────────────────────────────────────

async def _get_user_context(update: Update) -> tuple[UserPaths | None, dict | None]:
    """Return (paths, user_cfg) for the sender, or send error and return (None, None)."""
    user_id  = update.effective_user.id
    user_cfg = load_user(user_id)
    if user_cfg is None:
        await update.message.reply_text(
            "No estás autorizado para usar este bot.\n"
            "Pide al administrador que añada tu ID a users.json.\n"
            "Puedes ver tu ID con /whoami."
        )
        return None, None
    return get_user_paths(user_id), user_cfg


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _typing(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await context.bot.send_chat_action(
        chat_id=update.effective_chat.id, action=ChatAction.TYPING
    )


async def _send_long(message, text: str) -> None:
    """Split responses that exceed Telegram's 4096 char limit."""
    for i in range(0, len(text), 4000):
        await message.reply_text(text[i : i + 4000])


def _load_profile(paths: UserPaths) -> dict:
    if paths.profile_file.exists():
        return json.loads(paths.profile_file.read_text())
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


def _history_append(role: str, content: str, paths: UserPaths) -> None:
    entries = _history_load_raw(paths)
    entries.append({"role": role, "content": content, "ts": datetime.now().isoformat()})
    paths.conversation_file.write_text(json.dumps(entries[-20:], indent=2, ensure_ascii=False))


def _history_get(paths: UserPaths, max_exchanges: int = 5, max_hours: int = 4) -> list[dict]:
    cutoff = (datetime.now() - timedelta(hours=max_hours)).isoformat()
    recent = [e for e in _history_load_raw(paths) if e.get("ts", "") >= cutoff]
    return recent[-(max_exchanges * 2):]


def _history_clear(paths: UserPaths) -> None:
    paths.conversation_file.write_text("[]")


def _history_load_raw(paths: UserPaths) -> list[dict]:
    if not paths.conversation_file.exists():
        return []
    try:
        return json.loads(paths.conversation_file.read_text())
    except Exception:
        return []


def _friendly_error(e: Exception) -> str:
    msg = str(e)
    if "Argument list too long" in msg:
        return "El contexto es demasiado largo. Prueba /sync para refrescar los datos e inténtalo de nuevo."
    if "timed out" in msg.lower() or "timeout" in msg.lower() or "TimeoutExpired" in type(e).__name__:
        return "Claude tardó demasiado en responder (límite 5 min). Inténtalo de nuevo."
    if "empty response" in msg or "no output" in msg:
        return "Claude no devolvió respuesta. Inténtalo de nuevo en un momento."
    return f"Error: {msg}"


def _load_journal_recent(paths: UserPaths, days: int = 14) -> list[dict]:
    if not paths.journal_file.exists():
        return []
    entries = json.loads(paths.journal_file.read_text())
    cutoff = str(date.today() - timedelta(days=days))
    return [e for e in entries if e.get("date", "") >= cutoff]


# ── Commands ──────────────────────────────────────────────────────────────────

async def cmd_whoami(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show the caller's Telegram user ID — useful for setting up users.json."""
    user = update.effective_user
    user_cfg = load_user(user.id)
    status = f"✓ Registrado como *{user_cfg['name']}*" if user_cfg else "⚠️ No registrado en este bot"
    await update.message.reply_text(
        f"Tu Telegram ID: `{user.id}`\n"
        f"Nombre: {user.full_name}\n"
        f"{status}",
        parse_mode="Markdown",
    )


async def cmd_sync(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, user_cfg = await _get_user_context(update)
    if paths is None:
        return
    await update.message.reply_text("Syncing last 6 months from Garmin Connect...")
    try:
        saved = sync_activities(paths, user_cfg["garmin_email"], user_cfg["garmin_password"])
        calculate_metrics(paths)
        _history_clear(paths)
        msg = f"✓ Done. {len(saved)} new activities downloaded, metrics updated."
        if not saved:
            msg = "✓ Done. No new activities since last sync. Metrics refreshed."
        await update.message.reply_text(msg)
    except Exception as e:
        log.exception("sync failed")
        await update.message.reply_text(f"Sync failed: {e}")


async def cmd_estado(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    if not paths.current_metrics.exists():
        await update.message.reply_text("No metrics yet — run /sync first.")
        return
    try:
        await _typing(update, context)
        prompt = build_prompt("status", paths)
        await _send_long(update.message, ask_claude(prompt))
    except Exception as e:
        log.exception("estado failed")
        await update.message.reply_text(_friendly_error(e))


async def cmd_analizar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    if not paths.current_metrics.exists():
        await update.message.reply_text("No metrics yet — run /sync first.")
        return
    try:
        extra = {"journal_recent": _load_journal_recent(paths)}
        if paths.current_analysis.exists():
            await update.message.reply_text("Actualizando el análisis con los últimos entrenamientos... (puede tardar un momento)")
            extra["previous_analysis"] = paths.current_analysis.read_text()
            template = "analysis_update"
        else:
            await update.message.reply_text("Analizando los últimos 6 meses... (puede tardar un momento)")
            template = "analysis"
        await _typing(update, context)
        prompt = build_prompt(template, paths, extra=extra)
        result = ask_claude(prompt)
        paths.current_analysis.write_text(result)
        await _send_long(update.message, result)
    except Exception as e:
        log.exception("analizar failed")
        await update.message.reply_text(_friendly_error(e))


async def cmd_resumen(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    if not paths.current_metrics.exists():
        await update.message.reply_text("No metrics yet — run /sync first.")
        return
    try:
        await update.message.reply_text("Generando resumen y predicciones...")
        await _typing(update, context)
        profile   = _load_profile(paths)
        next_race = _next_a_race(profile)
        extra     = {"next_a_race": next_race}
        if next_race:
            extra["weeks_until_race"] = _weeks_until(next_race["date"])
        prompt = build_prompt("summary", paths, extra=extra)
        await _send_long(update.message, ask_claude(prompt))
    except Exception as e:
        log.exception("resumen failed")
        await update.message.reply_text(_friendly_error(e))


async def cmd_semana(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    if not paths.current_metrics.exists():
        await update.message.reply_text("No metrics yet — run /sync first.")
        return
    if not paths.current_plan.exists() and not paths.pending_plan.exists():
        await update.message.reply_text("No hay ningún plan activo. Genera uno con /plan.")
        return
    try:
        await update.message.reply_text("Preparando el plan de esta semana...")
        await _typing(update, context)
        profile   = _load_profile(paths)
        next_race = _next_a_race(profile)
        extra: dict = {}
        if next_race:
            extra["next_a_race"]      = next_race
            extra["weeks_until_race"] = _weeks_until(next_race["date"])
        prompt = build_prompt("weekly", paths, extra=extra if extra else None)
        await _send_long(update.message, ask_claude(prompt))
    except Exception as e:
        log.exception("semana failed")
        await update.message.reply_text(_friendly_error(e))


async def cmd_hoy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    if not paths.current_metrics.exists():
        await update.message.reply_text("No metrics yet — run /sync first.")
        return
    try:
        await update.message.reply_text("Preparando tu entrenamiento de hoy...")
        await _typing(update, context)
        profile   = _load_profile(paths)
        next_race = _next_a_race(profile)
        extra: dict = {"journal_recent": _load_journal_recent(paths, 7)}
        if next_race:
            extra["next_a_race"]      = next_race
            extra["weeks_until_race"] = _weeks_until(next_race["date"])
        prompt = build_prompt("today", paths, extra=extra)
        await _send_long(update.message, ask_claude(prompt))
    except Exception as e:
        log.exception("hoy failed")
        await update.message.reply_text(_friendly_error(e))


async def cmd_plan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    profile   = _load_profile(paths)
    next_race = _next_a_race(profile)
    if not next_race:
        await update.message.reply_text(
            "No hay ninguna carrera A en tu calendario. "
            "Añade una con /nueva_carrera o edita tu profile.json."
        )
        return
    weeks        = _weeks_until(next_race["date"])
    instructions = " ".join(context.args).strip() if context.args else ""
    has_plan     = paths.current_plan.exists() or paths.pending_plan.exists()

    try:
        if has_plan:
            msg      = f"Actualizando el plan para *{next_race['name']}* con los últimos entrenamientos ({weeks} semanas restantes)..."
            template = "plan_update"
        else:
            msg      = f"Generando plan de temporada para *{next_race['name']}* ({weeks} semanas)..."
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
        prompt    = build_prompt(template, paths, extra=extra)
        plan_text = ask_claude(prompt)
        paths.pending_plan.write_text(plan_text)
        _history_clear(paths)
        _history_append("assistant", plan_text, paths)
        await _send_long(update.message, plan_text)
        action = "actualizado" if has_plan else "generado"
        await update.message.reply_text(
            f"Plan {action} pero *aún no guardado*.\n"
            "Ajusta lo que quieras — puedes seguir hablando conmigo.\n"
            "Cuando estés conforme escribe /guardar_plan.",
            parse_mode="Markdown",
        )
    except Exception as e:
        log.exception("plan failed")
        await update.message.reply_text(_friendly_error(e))


async def cmd_guardar_plan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    if not paths.pending_plan.exists():
        await update.message.reply_text("No hay ningún plan pendiente. Genera uno con /plan.")
        return
    import shutil
    shutil.copy(paths.pending_plan, paths.current_plan)
    paths.pending_plan.unlink()
    await update.message.reply_text("✓ Plan guardado. Consúltalo cuando quieras con /ver_plan.")


async def cmd_ver_plan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    if paths.pending_plan.exists():
        await update.message.reply_text("⚠️ Plan pendiente de guardar — escribe /guardar_plan cuando estés conforme.")
        await _send_long(update.message, paths.pending_plan.read_text())
    elif paths.current_plan.exists():
        await _send_long(update.message, paths.current_plan.read_text())
    else:
        await update.message.reply_text("No hay ningún plan. Genera uno con /plan.")


async def cmd_dieta(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    try:
        await update.message.reply_text("Generando propuesta nutricional semanal...")
        await _typing(update, context)
        extra     = {"journal_recent": _load_journal_recent(paths, 7)}
        prompt    = build_prompt("diet", paths, extra=extra)
        diet_text = ask_claude(prompt)
        paths.current_diet.write_text(diet_text)
        _history_clear(paths)
        _history_append("assistant", diet_text, paths)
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
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    if not paths.current_diet.exists():
        await update.message.reply_text("No hay ninguna dieta guardada. Genera una con /dieta.")
        return
    await _send_long(update.message, paths.current_diet.read_text())


async def cmd_alerta(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    if not paths.current_metrics.exists():
        await update.message.reply_text("No metrics yet — run /sync first.")
        return
    try:
        await _typing(update, context)
        prompt = build_prompt("overtraining", paths)
        await _send_long(update.message, ask_claude(prompt))
    except Exception as e:
        log.exception("alerta failed")
        await update.message.reply_text(_friendly_error(e))


async def cmd_nota(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    text = " ".join(context.args) if context.args else ""
    if not text:
        await update.message.reply_text("Usage: /nota <tu nota>\nEjemplo: /nota Piernas muy pesadas, dormí mal")
        return
    entries = json.loads(paths.journal_file.read_text()) if paths.journal_file.exists() else []
    entries.append({"date": str(date.today()), "note": text})
    paths.journal_file.write_text(json.dumps(entries, indent=2, ensure_ascii=False))
    await update.message.reply_text(f"✓ Nota guardada: \"{text}\"")


async def cmd_carreras(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    profile = _load_profile(paths)
    races   = sorted(profile.get("target_races", []), key=lambda r: r.get("date", ""))
    if not races:
        await update.message.reply_text("No hay carreras en tu calendario.\nAñade una con /nueva_carrera")
        return

    today = str(date.today())
    lines = ["*Carreras programadas:*\n"]
    for r in races:
        weeks  = _weeks_until(r["date"])
        status = f"{weeks}w left" if r["date"] >= today else "✓ completada"
        priority_label = {"A": "🔴 A", "B": "🟡 B", "C": "⚪ C"}.get(r.get("priority", ""), r.get("priority", ""))
        lines.append(
            f"{priority_label} *{r['name']}*\n"
            f"   📅 {r['date']} ({r.get('distance', '?')}) — {status}"
        )
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_nueva_carrera(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    raw   = " ".join(context.args) if context.args else ""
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

    profile = _load_profile(paths)
    profile.setdefault("target_races", []).append({
        "name":      name,
        "date":      race_date,
        "distance":  distance.lower(),
        "priority":  priority.upper(),
        "goal_time": None,
        "notes":     "",
    })
    paths.profile_file.write_text(json.dumps(profile, indent=2, ensure_ascii=False))
    await update.message.reply_text(
        f"✓ Carrera añadida:\n*{name}* — {race_date} ({distance}) — Prioridad {priority.upper()}",
        parse_mode="Markdown",
    )


async def cmd_registrar_carrera(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    raw   = " ".join(context.args) if context.args else ""
    parts = [p.strip() for p in raw.split("|")]

    if len(parts) < 4:
        await update.message.reply_text(
            "Formato:\n"
            "/registrar_carrera nombre|fecha|distancia|tiempo[|pos_general][|pos_categoria][|notas]\n\n"
            "Ejemplo:\n"
            "/registrar_carrera 10K Parque|2026-05-10|10k|42:30|45|8|Me faltó fondo al final\n\n"
            "Distancias: 5k, 10k, media_maraton, maraton, sprint, olimpico, medio, iron",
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
    save_race(race, paths.races_dir)
    await update.message.reply_text(
        f"✓ Resultado guardado:\n"
        f"*{name}* — {race_date} — {total_time}"
        + (f" — Pos. {pos_overall}" if pos_overall else ""),
        parse_mode="Markdown",
    )


async def cmd_resultados(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    races = load_all_races(paths.races_dir)
    if not races:
        await update.message.reply_text(
            "No hay resultados de carreras guardados.\n"
            "Añade uno con /registrar_carrera o haz /sync si tienes carreras marcadas en Garmin."
        )
        return

    lines = ["*Historial de resultados:*\n"]
    for r in races:
        res  = r.get("result", {})
        time = res.get("total_time", "?")
        pos  = f" — Pos. {res['position_overall']}" if res.get("position_overall") else ""
        src  = " _(Garmin)_" if r.get("source") == "garmin" else ""
        lines.append(f"🏅 *{r['name']}*{src}\n   📅 {r['date']} ({r.get('distance','?')}) — {time}{pos}")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "*Comandos disponibles:*\n\n"
        "👤 /whoami — Ver tu Telegram ID\n\n"
        "📡 /sync — Descargar últimos 6 meses de Garmin\n"
        "⚡ /estado — Check rápido de forma actual\n"
        "🔍 /analizar — Análisis profundo (actualiza el anterior con datos nuevos)\n"
        "📊 /resumen — Resumen + predicciones de tiempos\n\n"
        "📅 /semana — Plan de entrenamiento de esta semana\n"
        "🏋 /hoy — Entrenamiento de hoy, bien explicado\n\n"
        "🗓 /plan — Generar o actualizar el plan de temporada\n"
        "💾 /guardar_plan — Guardar el plan cuando estés conforme\n"
        "📋 /ver_plan — Ver el plan (guardado o pendiente)\n\n"
        "🥗 /dieta — Propuesta nutricional semanal\n"
        "🍽 /ver_dieta — Ver la dieta guardada\n\n"
        "🚨 /alerta — Comprobar riesgo de sobreentrenamiento\n\n"
        "🏁 /carreras — Carreras futuras del calendario\n"
        "➕ /nueva_carrera — Añadir carrera futura\n"
        "🏅 /resultados — Historial de resultados\n"
        "✍️ /registrar_carrera — Guardar resultado de una carrera\n\n"
        "📝 /nota <texto> — Sensación post-entreno\n\n"
        "💬 *Chat libre* — Cualquier pregunta con contexto completo"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def handle_free_chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    paths, _ = await _get_user_context(update)
    if paths is None:
        return
    user_text = update.message.text
    try:
        _history_append("user", user_text, paths)
        await _typing(update, context)
        extra     = {
            "user_message":   user_text,
            "journal_recent": _load_journal_recent(paths, 7),
        }
        profile   = _load_profile(paths)
        next_race = _next_a_race(profile)
        if next_race:
            extra["next_a_race"]      = next_race
            extra["weeks_until_race"] = _weeks_until(next_race["date"])

        history  = _history_get(paths, max_exchanges=5, max_hours=4)
        prompt   = build_prompt("chat", paths, extra=extra, history=history)
        response = ask_claude(prompt)
        _history_append("assistant", response, paths)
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

    app.add_handler(CommandHandler("whoami",             cmd_whoami))
    app.add_handler(CommandHandler("sync",               cmd_sync))
    app.add_handler(CommandHandler("estado",             cmd_estado))
    app.add_handler(CommandHandler("analizar",           cmd_analizar))
    app.add_handler(CommandHandler("resumen",            cmd_resumen))
    app.add_handler(CommandHandler("semana",             cmd_semana))
    app.add_handler(CommandHandler("hoy",                cmd_hoy))
    app.add_handler(CommandHandler("plan",               cmd_plan))
    app.add_handler(CommandHandler("guardar_plan",       cmd_guardar_plan))
    app.add_handler(CommandHandler("ver_plan",           cmd_ver_plan))
    app.add_handler(CommandHandler("dieta",              cmd_dieta))
    app.add_handler(CommandHandler("ver_dieta",          cmd_ver_dieta))
    app.add_handler(CommandHandler("alerta",             cmd_alerta))
    app.add_handler(CommandHandler("nota",               cmd_nota))
    app.add_handler(CommandHandler("carreras",           cmd_carreras))
    app.add_handler(CommandHandler("nueva_carrera",      cmd_nueva_carrera))
    app.add_handler(CommandHandler("resultados",         cmd_resultados))
    app.add_handler(CommandHandler("registrar_carrera",  cmd_registrar_carrera))
    app.add_handler(CommandHandler("help",               cmd_help))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_free_chat))
    app.add_error_handler(error_handler)

    log.info("Bot started. Polling...")
    app.run_polling()


if __name__ == "__main__":
    main()
