# Plan de migración multi-usuario

## Idea central

El bot de Telegram ya sabe quién habla con él: cada mensaje trae un `telegram_user_id` único. Usamos ese ID como clave para enrutar a los datos y credenciales correctas, sin ningún flujo de registro en el chat.

La contraseña de Garmin nunca se escribe en Telegram. Se configura una sola vez en un fichero `users.json` en el servidor, igual que ahora se hace con `.env`.

---

## Cómo funciona

### `users.json` (nuevo, gitignoreado)

```json
{
  "123456789": {
    "name": "Mateo",
    "garmin_email": "mateo@gmail.com",
    "garmin_password": "pass"
  },
  "987654321": {
    "name": "Novia",
    "garmin_email": "novia@gmail.com",
    "garmin_password": "pass"
  }
}
```

Se edita una sola vez desde el terminal. Los IDs de Telegram se obtienen con `/whoami` (comando nuevo que solo imprime el ID del usuario que lo llama).

### Estructura de datos

Cada usuario tiene su propio subdirectorio con exactamente la misma estructura que existe ahora:

```
data/
  users/
    123456789/          ← Mateo
      activities/
      metrics/current.json
      plans/training/current.txt
      plans/training/pending.txt
      plans/diet/current.txt
      plans/analysis/current.txt
      races/
      profile.json
      journal.json
      conversation.json
    987654321/          ← Novia
      activities/
      …
```

### Flujo por request

1. Llega un mensaje de Telegram
2. Bot extrae `user_id = update.effective_user.id`
3. Busca en `users.json` → obtiene credenciales Garmin + nombre
4. Construye `UserPaths(user_id)` → todas las rutas de ficheros de ese usuario
5. Ejecuta el comando normalmente — mismo código de siempre, solo cambian las rutas

Si el `user_id` no está en `users.json` → respuesta: "No estás autorizado para usar este bot."

---

## Cambios por fichero

| Fichero | Qué cambia | Tamaño |
|---------|-----------|--------|
| `config.py` | Añadir clase `UserPaths(user_id)` con todas las rutas derivadas | XS |
| `users.json` | Fichero nuevo (gitignoreado) con el mapeo ID → credenciales | XS |
| `bot/telegram_bot.py` | Extraer `user_id` al inicio de cada handler, construir `UserPaths`, pasar a helpers | M |
| `ai/layer.py` | `build_prompt()` recibe `paths` en vez de leer constantes globales | S |
| `garmin/sync.py` | `sync_activities(paths, garmin_email, garmin_password)` | S |
| `metrics/calculator.py` | `calculate_metrics(paths)` | XS |
| `races/recorder.py` | `save_race(race, races_dir)` y `load_all_races(races_dir)` | XS |
| NUEVO `/whoami` | Imprime el telegram_user_id del usuario que lo llama | XS |
| `migrate.py` | Script one-shot para mover los datos actuales de Mateo al nuevo directorio | XS |

**Lo que NO cambia:** prompts de IA, lógica de cada comando, modo POC vs API, Docker, Makefile.

---

## Migración de datos existentes

Un script `migrate.py` mueve los datos actuales (de Mateo) al nuevo subdirectorio:

```bash
python migrate.py 123456789   # tu telegram_user_id
```

Copia `data/activities/`, `data/races/`, `data/plans/`, `data/profile.json`, etc. a `data/users/123456789/`. Los datos originales quedan intactos hasta confirmar que todo funciona.

---

## Credenciales Garmin — token cacheado (opcional, fase 2)

En una segunda iteración se puede evitar guardar la contraseña en texto plano usando el token OAuth que cachea `python-garminconnect`:

- Primera sync: autenticar con email + password de `users.json`, guardar token en `data/users/{id}/garmin_token`
- Syncs siguientes: usar el token directamente, sin tocar la contraseña
- Si el token expira: re-autenticar con la contraseña automáticamente

Para uso entre dos personas de confianza la contraseña en texto plano en `users.json` es perfectamente válida. El token cacheado se puede añadir después sin tocar nada más.

---

## Estimación

2–3 días de trabajo concentrado. Los cambios son mecánicos y bien acotados. No hay refactoring de lógica de negocio.

**Rama:** `feature/multi-user`
