import json
import os
from datetime import datetime, timedelta

from dotenv import load_dotenv
from garminconnect import Garmin

from config import UserPaths
from races.recorder import build_race_result, save_race

load_dotenv()

_SPORT_MAP = {
    "running":             "running",
    "trail_running":       "running",
    "treadmill_running":   "running",
    "cycling":             "cycling",
    "road_biking":         "cycling",
    "mountain_biking":     "cycling",
    "indoor_cycling":      "cycling",
    "swimming":            "swimming",
    "open_water_swimming": "swimming",
    "lap_swimming":        "swimming",
}

_CATEGORY_KEYWORDS: dict[str, list[str]] = {
    "threshold": ["umbral", "threshold", "tempo", "lactato", "ritmo de carrera", "4mmol"],
    "fartlek":   ["fartlek"],
    "interval":  ["interval", "serie", "repetici", "vo2", "cuestas", "sprint"],
    "long_run":  ["largo", "long run", "fondo", "rodaje largo", "tirada"],
    "recovery":  ["recovery", "recupera", "suave", "easy", "regenera", "rodaje suave"],
    "brick":     ["brick", "transici"],
    "strength":  ["fuerza", "strength", "gym", "core", "muscula"],
}

MONTHS_BACK = 6


def sync_activities(
    paths: UserPaths,
    garmin_email: str,
    garmin_password: str,
) -> list[dict]:
    """Download activities for the given user. Returns newly saved ones."""
    client = Garmin(garmin_email, garmin_password)
    client.login()

    end   = datetime.now() + timedelta(days=1)
    start = end - timedelta(days=MONTHS_BACK * 30)

    raw_activities = client.get_activities_by_date(
        start.strftime("%Y-%m-%d"),
        end.strftime("%Y-%m-%d"),
    )

    saved = []
    for raw in raw_activities:
        activity = _normalize(raw)
        path = paths.activities_dir / f"{activity['id']}.json"
        if not path.exists():
            laps = _extract_splits(raw, client, activity["id"])
            if laps:
                activity["laps"] = laps
            activity["workout_category"] = _infer_workout_category(activity["name"], laps)
            path.write_text(json.dumps(activity, indent=2, ensure_ascii=False))
            saved.append(activity)

        if _is_race(raw):
            _save_race_from_garmin(raw, client, paths)

    return saved


def _is_race(raw: dict) -> bool:
    event_type = (raw.get("eventType") or {}).get("typeKey", "")
    return event_type.lower() == "race"


def _save_race_from_garmin(raw: dict, client: Garmin, paths: UserPaths) -> None:
    activity_id = str(raw.get("activityId", ""))
    date        = (raw.get("startTimeLocal") or "")[:10]
    name        = raw.get("activityName") or "Race"
    type_key    = (raw.get("activityType") or {}).get("typeKey", "")
    distance_km = round((raw.get("distance") or 0) / 1000, 2)
    duration_s  = raw.get("duration") or 0
    hr_avg      = raw.get("averageHR")
    hr_max      = raw.get("maxHR")

    total_time = _seconds_to_time(int(duration_s))
    distance   = _infer_distance_label(type_key, distance_km)
    splits     = _extract_splits(raw, client, activity_id)

    race = build_race_result(
        name=name,
        date=date,
        distance=distance,
        total_time=total_time,
        hr_avg=hr_avg,
        hr_max=hr_max,
        splits=splits,
        garmin_activity_id=activity_id,
        source="garmin",
    )
    save_race(race, paths.races_dir)


def _extract_splits(raw: dict, client: Garmin, activity_id: str) -> dict:
    """Try to get lap/split data. Returns empty dict if not available."""
    try:
        splits_data = client.get_activity_splits(activity_id)
        laps = splits_data.get("lapDTOs") or []
        if not laps:
            return {}

        result = {}
        for i, lap in enumerate(laps, 1):
            lap_distance_km = round((lap.get("distance") or 0) / 1000, 2)
            lap_duration_s  = lap.get("duration") or 0
            lap_hr          = lap.get("averageHR")
            intensity = lap.get("intensity") or lap.get("intensityType") or lap.get("lapTrigger")
            entry = {
                "distance_km": lap_distance_km,
                "time":        _seconds_to_time(int(lap_duration_s)),
                "hr_avg":      lap_hr,
            }
            if intensity:
                entry["intensity"] = intensity
            if lap_distance_km > 0 and lap_duration_s > 0:
                pace = (lap_duration_s / 60) / lap_distance_km
                entry["pace_min_per_km"] = round(pace, 2)
            result[f"lap_{i}"] = entry
        return result
    except Exception:
        return {}


def _normalize(raw: dict) -> dict:
    type_key  = (raw.get("activityType") or {}).get("typeKey", "other")
    elevation = raw.get("elevationGain")
    return {
        "id":               str(raw.get("activityId", "")),
        "date":             (raw.get("startTimeLocal") or "")[:10],
        "name":             raw.get("activityName") or "",
        "description":      raw.get("description") or None,
        "type":             _SPORT_MAP.get(type_key, type_key),
        "distance_km":      round((raw.get("distance") or 0) / 1000, 2),
        "duration_min":     round((raw.get("duration") or 0) / 60, 1),
        "hr_avg":           raw.get("averageHR"),
        "hr_max":           raw.get("maxHR"),
        "aerobic_te":       raw.get("aerobicTrainingEffect"),
        "anaerobic_te":     raw.get("anaerobicTrainingEffect"),
        "elevation_gain_m": round(elevation, 0) if elevation else None,
        "is_race":          _is_race(raw),
        "source":           "garmin",
    }


def _infer_workout_category(name: str, laps: dict) -> str:
    lower = name.lower()
    for category, keywords in _CATEGORY_KEYWORDS.items():
        if any(kw in lower for kw in keywords):
            return category
    if laps and len(laps) >= 6:
        lap_vals = list(laps.values())
        avg_dist = sum(l.get("distance_km", 0) for l in lap_vals) / len(lap_vals)
        if avg_dist < 0.5:
            return "interval"
    return "general"


def _seconds_to_time(seconds: int) -> str:
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def _infer_distance_label(type_key: str, distance_km: float) -> str:
    if "swim" in type_key:
        return "swimming_race"
    if "running" in type_key or "run" in type_key:
        if distance_km < 6:   return "5k"
        if distance_km < 11:  return "10k"
        if distance_km < 22:  return "media_maraton"
        return "maraton"
    if "cycling" in type_key or "bik" in type_key:
        return "cycling_race"
    if "triathlon" in type_key:
        if distance_km < 15:  return "sprint"
        if distance_km < 55:  return "olimpico"
        if distance_km < 120: return "medio"
        return "iron"
    return "otro"


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("Usage: python -m garmin.sync <telegram_user_id>")
        sys.exit(1)
    from config import get_user_paths
    from users import load_user
    uid = int(sys.argv[1])
    cfg = load_user(uid)
    if not cfg:
        print(f"User {uid} not found in users.json")
        sys.exit(1)
    p = get_user_paths(uid)
    saved = sync_activities(p, cfg["garmin_email"], cfg["garmin_password"])
    print(f"Synced {len(saved)} new activities")
    for a in saved:
        race_tag = " [RACE]" if a.get("is_race") else ""
        print(f"  {a['date']}  {a['type']}  {a['distance_km']} km{race_tag}")
