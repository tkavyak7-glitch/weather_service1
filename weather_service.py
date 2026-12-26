import difflib
import re
import threading
import time
from datetime import datetime
import requests

_CACHE = {}
_CACHE_LOCK = threading.Lock()
WEATHER_CACHE_TTL = 900
GEO_CACHE_TTL = 86400

SCHEME = "https" + "://"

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

WEATHER_CODES = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Foggy", 48: "Depositing rime fog", 51: "Light drizzle",
    53: "Moderate drizzle", 55: "Dense drizzle", 56: "Light freezing drizzle",
    57: "Dense freezing drizzle", 61: "Slight rain", 63: "Moderate rain",
    65: "Heavy rain", 66: "Light freezing rain", 67: "Heavy freezing rain",
    71: "Slight snow fall", 73: "Moderate snow fall", 75: "Heavy snow fall",
    77: "Snow grains", 80: "Slight rain showers", 81: "Moderate rain showers",
    82: "Violent rain showers", 85: "Slight snow showers",
    86: "Heavy snow showers", 95: "Thunderstorm",
    96: "Thunderstorm with slight hail", 99: "Thunderstorm with heavy hail",
}

def get_weather_description(code):
    return WEATHER_CODES.get(code, f"Unknown weather ({code})")

class WeatherAPIError(Exception):
    pass

def request_json(url, params, retries=3, timeout=20, headers=None):
    last_error = None
    for attempt in range(retries):
        try:
            response = requests.get(url, params=params, headers=headers, timeout=timeout)
            if response.status_code == 429:
                if attempt < retries - 1:
                    retry_after = response.headers.get("Retry-After")
                    wait_sec = float(retry_after) if (retry_after and retry_after.isdigit()) else (2 ** (attempt + 1))
                    time.sleep(min(wait_sec, 10))
                    continue
                raise WeatherAPIError("Weather server is temporarily busy (rate limit reached). Please wait a few seconds and try again.")
            response.raise_for_status()
            return response.json()
        except WeatherAPIError:
            raise
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as error:
            last_error = error
            if attempt < retries - 1:
                time.sleep(1.5)
        except requests.exceptions.RequestException as error:
            raise WeatherAPIError(f"Weather service error: {error}")
    raise WeatherAPIError(f"Failed to connect to weather service: {last_error}")

COMMON_CITIES = [
    "Hyderabad", "Secunderabad", "Visakhapatnam", "Vijayawada", "Guntur",
    "Nellore", "Kurnool", "Rajahmundry", "Tirupati", "Kakinada", "Kadapa",
    "Anantapur", "Chittoor", "Ongole", "Eluru", "Machilipatnam", "Vizianagaram",
    "Srikakulam", "Bengaluru", "Bangalore", "Chennai", "Mumbai", "Delhi",
    "New Delhi", "Kolkata", "Pune", "Ahmedabad", "Jaipur", "Lucknow",
    "Chandigarh", "Bhopal", "Indore", "Patna", "Ranchi", "Bhubaneswar",
    "Guwahati", "Thiruvananthapuram", "Kochi", "Coimbatore", "Madurai",
    "London", "New York", "Tokyo", "Paris", "Dubai", "Singapore", "Sydney",
]

def fix_city_spelling(name):
    if len(name) < 4:
        return name
    matches = difflib.get_close_matches(name.title(), COMMON_CITIES, n=1, cutoff=0.82)
    return matches[0] if matches else name

def _search_nominatim(place):
    try:
        url = SCHEME + "nominatim.openstreetmap.org/search"
        data = request_json(
            url,
            {"q": place, "format": "jsonv2", "limit": 1},
            headers={"User-Agent": "weather-chatbot-internship/1.0"},
        )
        if data:
            item = data[0]
            return {
                "name": item.get("name") or place,
                "full_name": item.get("display_name", place),
                "latitude": float(item["lat"]),
                "longitude": float(item["lon"]),
            }
    except WeatherAPIError:
        pass
    return None

def _geocode(name, hints, require_hint=False):
    url = SCHEME + "https://open-meteo.com"
    params = {"name": name, "count": 10, "language": "en", "format": "json"}
    results = request_json(url, params).get("results") or []
    if not results:
        return None
    if hints:
        for res in results:
            admin_parts = [
                str(res.get("admin1", "")).lower(),
                str(res.get("admin2", "")).lower(),
                str(res.get("admin3", "")).lower(),
                str(res.get("country", "")).lower(),
            ]
            if all(any(h in part for part in admin_parts) for h in hints):
                full_parts = [res["name"]] + [res[k] for k in ("admin2", "admin1", "country") if res.get(k)]
                res["full_name"] = ", ".join(full_parts)
                return res
        if require_hint:
            return None
    res = results[0]
    full_parts = [res["name"]] + [res[k] for k in ("admin2", "admin1", "country") if res.get(k)]
    res["full_name"] = ", ".join(full_parts)
    return res

def get_coordinates(place):
    cache_key = f"geo:{place.strip().lower()}"
    cached = _get_cached(cache_key)
    if cached is not None:
        return cached
    parts = [p.strip() for p in place.split(",") if p.strip()]
    if not parts:
        return None
    name = parts[0]
    hints = [p.lower() for p in parts[1:]]
    if not hints:
        name = fix_city_spelling(name)
        place = name
    location = _geocode(name, hints, require_hint=bool(hints))
    if location:
        _set_cached(cache_key, location, GEO_CACHE_TTL)
        return location
    words = name.split()
    for k in range(len(words) - 1, 0, -1):
        location = _geocode(" ".join(words[:k]), [w.lower() for w in words[k:]] + hints, require_hint=True)
        if location:
            _set_cached(cache_key, location, GEO_CACHE_TTL)
            return location
    location = _search_nominatim(place)
    if location:
        _set_cached(cache_key, location, GEO_CACHE_TTL)
    return location

def get_weather(latitude, longitude):
    lat_key = round(float(latitude), 2)
    lon_key = round(float(longitude), 2)
    cache_key = f"weather:{lat_key}:{lon_key}"
    cached = _get_cached(cache_key)
    if cached is not None:
        return cached
    url = SCHEME + "https://open-meteo.com"
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "forecast_days": 16,
        "timezone": "auto",
    }
    data = request_json(url, params)
    _set_cached(cache_key, data, WEATHER_CACHE_TTL)
    return data

def format_day_label(date_str, index):
    date_obj = datetime.strptime(date_str, "%Y-%m-%d")
    day_name = date_obj.strftime("%A, %b %d")
    if index == 0:
        return f"Today ({day_name})"
    if index == 1:
        return f"Tomorrow ({day_name})"
    return day_name

def show_day_forecast(weather, index):
    daily = weather["daily"]
    label = format_day_label(daily["time"][index], index)
    t_max = daily["temperature_2m_max"][index]
    t_min = daily["temperature_2m_min"][index]
    rain = daily["precipitation_probability_max"][index]
    desc = get_weather_description(daily["weather_code"][index])
    print(f"\n{label}:")
    print(f"  Condition : {desc}")
    print(f"  Temp      : {t_min}°C - {t_max}°C")
    print(f"  Rain Prob : {rain}%")
    if index == 0:
        current = weather["current"]
        print("\n--- Right now ---")
        print("Temperature:", current["temperature_2m"], "°C")
        print("Humidity:", current["relative_humidity_2m"], "%")
        print("Wind Speed:", current["wind_speed_10m"], "km/h")
        print("Condition:", get_weather_description(current["weather_code"]))

def show_weekly_forecast(weather):
    print("\n========== 7 DAY FORECAST ==========")
    for i in range(min(7, len(weather["daily"]["time"]))):
        show_day_forecast(weather, i)

KNOWN_WORDS = [
    "today", "tonight", "tomorrow", "overmorrow", "yesterday", "after",
    "week", "weekly", "weekend", "current", "upcoming", "coming",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
]

PROTECTED_WORDS = {
    "later", "ahead", "forecast", "weather", "next", "from", "days",
    "will", "what", "about", "after", "before", "seek", "peek", "weak",
    "reek", "alter", "water", "sunny", "sundar", "sunder", "monsoon",
    "could", "would", "should", "whether", "heard", "heart", "need", "feel",
}

SLANG = {
    "tmrw": "tomorrow", "tmr": "tomorrow", "tomo": "tomorrow",
    "2morrow": "tomorrow", "2moro": "tomorrow", "2mrw": "tomorrow",
    "tom": "tomorrow", "tonite": "tonight", "2day": "today",
    "2nite": "tonight", "mon": "monday", "tue": "tuesday",
    "tues": "tuesday", "wed": "wednesday", "thu": "thursday",
    "thur": "thursday", "thurs": "thursday", "fri": "friday",
}

_NON_WEEKDAY_PREV = {
    "sun": {"the", "a", "no", "any", "hot", "bright", "afternoon", "morning", "evening", "summer", "winter", "direct", "in", "under", "much"},
    "sat": {"i", "we", "they", "he", "she", "you", "who", "just", "has", "have"},
}

NUMBER_WORDS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
    "eleven": "11", "twelve": "12", "thirteen": "13", "fourteen": "14",
    "fifteen": "15", "sixteen": "16",
}

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

def normalize_text(text):
    text = text.lower().strip()
    raw_words = re.findall(r"[a-z0-9]+", text)
    words = []
    for idx, word in enumerate(raw_words):
