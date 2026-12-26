import difflib
import re
import threading
import time
from datetime import datetime

import requests

# Simple thread-safe in-memory cache to prevent 429 rate-limit errors on Render
_CACHE = {}
_CACHE_LOCK = threading.Lock()
WEATHER_CACHE_TTL = 900      # 15 minutes for weather forecasts
GEO_CACHE_TTL = 86400        # 24 hours for city/village coordinates


def _get_cached(key):
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry and time.time() < entry["expires_at"]:
            return entry["value"]
        if entry:
            del _CACHE[key]
    return None


def _set_cached(key, value, ttl):
    with _CACHE_LOCK:
        _CACHE[key] = {"value": value, "expires_at": time.time() + ttl}


# 1. Convert weather codes into descriptions
WEATHER_CODES = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snowfall",
    73: "Moderate snowfall",
    75: "Heavy snowfall",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with hail",
    99: "Thunderstorm with heavy hail",
}


def get_weather_description(code):
    return WEATHER_CODES.get(code, "Unknown weather condition")


class WeatherAPIError(Exception):
    """Raised when the weather service cannot be reached."""


def request_json(url, params, retries=3, timeout=20, headers=None):
    """GET a URL and return JSON. Retries on slow/failed connections
    and 429 rate limits instead of crashing the whole program."""
    for attempt in range(retries):
        try:
            response = requests.get(url, params=params, headers=headers,
                                    timeout=timeout)
            if response.status_code == 429:
                if attempt < retries - 1:
                    retry_after = response.headers.get("Retry-After")
                    wait_sec = float(retry_after) if (retry_after and retry_after.isdigit()) else (2 ** (attempt + 1))
                    time.sleep(min(wait_sec, 10))
                    continue
                raise WeatherAPIError(
                    "Weather server is temporarily busy (rate limit reached). "
                    "Please wait a few seconds and try again."
                )
            response.raise_for_status()
            return response.json()
        except WeatherAPIError:
            raise
        except (requests.exceptions.ConnectionError,
                requests.exceptions.Timeout):
            if attempt < retries - 1:
                time.sleep(1.5)
        except requests.exceptions.RequestException as error:
            raise WeatherAPIError(f"Weather service error: {error}")
    raise WeatherAPIError(
        "Could not connect to the weather service (connection timed out). "
        "Please check your internet connection, turn off VPN/proxy if you use "
        "one, and try again.")


# 2. Get coordinates of a city, town OR village
def _build_location(name, latitude, longitude, full_name):
    return {"name": name, "latitude": latitude,
            "longitude": longitude, "full_name": full_name}


def _score(result, hints, name):
    """Pick the best match when many places share a name (common for villages)."""
    area = " ".join(str(result.get(k, "")) for k in
                    ("admin1", "admin2", "admin3", "admin4", "country")).lower()
    score = 0
    for h in hints:
        if not h:
            continue
        if len(h) <= 2:
            if re.search(rf"\b{re.escape(h)}\b", area):
                score += 10
        elif h in area:
            score += 10                                     # district/state matches
    if result.get("name", "").lower() == name.lower():
        score += 5                                          # exact name
    score += min(result.get("population") or 0, 10_000_000) / 10_000_000
    return score


def _search_nominatim(place):
    """Backup search in OpenStreetMap - it knows many small villages and
    hamlets that the main geocoder does not."""
    try:
        data = request_json(
            "https://openstreetmap.org",
            {"q": place, "format": "jsonv2", "limit": 1},
            headers={"User-Agent": "weather-chatbot-internship/1.0"},
        )
    except WeatherAPIError:
        return None
    if not data:
        return None
    item = data[0]
    full_name = item.get("display_name", place)
    name = item.get("name") or full_name.split(",")[0]
    return _build_location(name, float(item["lat"]), float(item["lon"]), full_name)


def _geocode(name, hints, require_hint=False):
    """Search the main geocoder; returns a location dict or None."""
    url = "https://open-meteo.com"
    params = {"name": name, "count": 10, "language": "en", "format": "json"}
    results = request_json(url, params).get("results") or []
    if not results:
        return None

    best = max(results, key=lambda r: _score(r, hints, name))
    if require_hint and _score(best, hints, name) < 10:
        return None                      # no district/state match -> don't guess

    pieces = [best["name"], best.get("admin2"), best.get("admin1"),
              best.get("country")]
    full_name = ", ".join(dict.fromkeys(x for x in pieces if x))
    return _build_location(best["name"], best["latitude"],
                           best["longitude"], full_name)


def get_coordinates(place):
    """place can be a city, town or village. For villages with common names,
    add the district/state: 'Kothapalli, Chittoor' or 'Kothapalli Chittoor'."""
    cache_key = f"geo:{place.strip().lower()}"
    cached = _get_cached(cache_key)
    if cached is not None:
        return cached

    parts = [p.strip() for p in place.split(",") if p.strip()]
    if not parts:
        return None
    name, hints = parts[0], [p.lower() for p in parts[1:]]

    # Normalize common Indian city spellings/former names (e.g. "Banglore"/"Bangalore" -> "Bengaluru")
    # unless the caller explicitly passed a different location hint (e.g. "Bangalore, Pakistan").
    if not hints:
        from code_mix import fix_city_spelling
        name = fix_city_spelling(name)
        place = name

    # 1. Search with the name as typed.
    location = _geocode(name, hints, require_hint=bool(hints))
    if location:
        _set_cached(cache_key, location, GEO_CACHE_TTL)
        return location

    # 2. "kothapalli chittoor" (no comma)
    words = name.split()
    for k in range(len(words) - 1, 0, -1):
        location = _geocode(" ".join(words[:k]),
                            [w.lower() for w in words[k:]] + hints,
                            require_hint=True)
        if location:
            _set_cached(cache_key, location, GEO_CACHE_TTL)
            return location

    # 3. Still not found (typical for small villages) -> OpenStreetMap
    location = _search_nominatim(place)
    if location:
        _set_cached(cache_key, location, GEO_CACHE_TTL)
    return location


# 3. Get weather information (today + up to 15 more days)
def get_weather(latitude, longitude):
    # Round coordinates to 2 decimals (~1.1 km) to maximize cache hits
    lat_key = round(float(latitude), 2)
    lon_key = round(float(longitude), 2)
    cache_key = f"weather:{lat_key}:{lon_key}"

    cached = _get_cached(cache_key)
    if cached is not None:
        return cached

    url = "https://open-meteo.com"
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "current": ",".join([
            "temperature_2m",
            "relative_humidity_2m",
            "precipitation",
            "wind_speed_10m",
            "weather_code",
        ]),
        "daily": ",".join([
            "temperature_2m_max",
            "temperature_2m_min",
            "precipitation_probability_max",
            "wind_speed_10m_max",
            "weather_code",
        ]),
        "forecast_days": 16,   # API maximum; the "week" view shows the first 7
        "timezone": "auto",  # dates match the city's local time
    }

    data = request_json(url, params)
    _set_cached(cache_key, data, WEATHER_CACHE_TTL)
    return data


# 4. Helpers to label days correctly
def day_label(index, date_str):
    """Return e.g. 'Tomorrow (Monday, 07 Dec 2026)'."""
    date = datetime.strptime(date_str, "%Y-%m-%d")
    pretty = date.strftime("%A, %d %b %Y")
    names = {0: "Today", 1: "Tomorrow", 2: "Day after tomorrow"}
    if index in names:
        return f"{names[index]} ({pretty})"
    return pretty


def show_day_forecast(weather, index):
    """Show the forecast for one day: 0 = today ... 6 = 6 days from now."""
    daily = weather["daily"]

    if index < 0 or index >= len(daily["time"]):
        print("Forecast is available only for the next 16 days.")
        return

    print("\n==========", day_label(index, daily["time"][index]), "==========")
    if index >= 7:
        print("(Long-range forecast - less accurate than the first 7 days)")
    print("Condition:", get_weather_description(daily["weather_code"][index]))
    print("Max Temperature:", daily["temperature_2m_max"][index], "°C")
    print("Min Temperature:", daily["temperature_2m_min"][index], "°C")
    print("Rain Probability:", daily["precipitation_probability_max"][index], "%")
    print("Max Wind Speed:", daily["wind_speed_10m_max"][index], "km/h")

    # For today, also show the live current conditions
    if index == 0:
        current = weather["current"]
        print("\n--- Right now ---")
