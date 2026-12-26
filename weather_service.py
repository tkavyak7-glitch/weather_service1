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
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Foggy",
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
    71: "Slight snow fall",
    73: "Moderate snow fall",
    75: "Heavy snow fall",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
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
                raise WeatherAPIError(
                    "Weather server is temporarily busy (rate limit reached). "
                    "Please wait a few seconds and try again."
                )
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
        data = request_json(
            "https://openstreetmap.org",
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
    url = "https://open-meteo.com"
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
                full_parts = [res["name"]] + [
                    res[k] for k in ("admin2", "admin1", "country") if res.get(k)
                ]
                res["full_name"] = ", ".join(full_parts)
                return res
        if require_hint:
            return None

    res = results[0]
    full_parts = [res["name"]] + [
        res[k] for k in ("admin2", "admin1", "country") if res.get(k)
    ]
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
        location = _geocode(
            " ".join(words[:k]),
            [w.lower() for w in words[k:]] + hints,
            require_hint=True,
        )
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

    url = "https://open-meteo.com"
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
    "tmrw": "tomorrow",
    "tmr": "tomorrow",
    "tomo": "tomorrow",
    "2morrow": "tomorrow",
    "2moro": "tomorrow",
    "2mrw": "tomorrow",
    "tom": "tomorrow",
    "tonite": "tonight",
    "2day": "today",
    "2nite": "tonight",
    "mon": "monday",
    "tue": "tuesday",
    "tues": "tuesday",
    "wed": "wednesday",
    "thu": "thursday",
    "thur": "thursday",
    "thurs": "thursday",
    "fri": "friday",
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
        prev = raw_words[idx - 1] if idx > 0 else ""
        if word == "sun" and prev not in _NON_WEEKDAY_PREV["sun"]:
            nxt = raw_words[idx + 1] if idx + 1 < len(raw_words) else ""
            if nxt not in {"out", "shine", "heat", "light", "down", "up", "is", "will"}:
                word = "sunday"
        elif word == "sat" and prev not in _NON_WEEKDAY_PREV["sat"]:
            word = "saturday"
        else:
            word = SLANG.get(word, word)
            word = NUMBER_WORDS.get(word, word)
            if len(word) >= 4 and word not in KNOWN_WORDS and word not in PROTECTED_WORDS:
                cutoff = 0.84 if len(word) <= 6 else 0.78
                match = difflib.get_close_matches(word, KNOWN_WORDS, n=1, cutoff=cutoff)
                if match:
                    word = match[0]
        words.append(word)
    return " ".join(words)


def parse_request(text, weather):
    text = normalize_text(text)
    dates = [datetime.strptime(d, "%Y-%m-%d") for d in weather["daily"]["time"]]
    total = len(dates)
    week = min(7, total)

    if text == "1":
        return [0]
    if text == "2":
        return [1]
    if text == "3":
        return list(range(week))

    if (
        re.search(r"\byesterday\b", text)
        or re.search(r"\b\d+\s+(?:days?|weeks?|months?)\s+ago\b", text)
        or re.search(r"\b(?:days?|weeks?|months?)\s+ago\b", text)
        or re.search(
            r"\blast\s+(?:week|month|year|night|morning|monday|"
            r"tuesday|wednesday|thursday|friday|saturday|sunday)\b",
            text,
        )
    ):
        return "PAST"

    if re.search(r"\b(?:next|following|coming)\s+month\b|\bin\s+\d+\s+months?\b", text):
        return "OUT"

    m = re.search(r"\b(?:in|after)\s+(\d+)\s+weeks?\b", text)
    if m:
        n = int(m.group(1)) * 7
        return [n] if n < total else "OUT"

    if re.search(r"\b(?:in|after)\s+a\s+week\b", text):
        return [7] if 7 < total else "OUT"

    m = re.search(r"\b(?:in|after)\s+(\d+)\s+days?\b", text) or re.search(
        r"\b(\d+)\s+days?\s+(?:later|ahead)\b", text
    )
    if m:
        n = int(m.group(1))
        return [n] if n < total else "OUT"

    m = (
        re.search(r"\b(?:next|coming|upcoming|following|for|within)\s+(\d+)\s+days?\b", text)
        or re.search(r"\b(\d+)\s+days?\s+(?:from|starting|since)\s+(?:today|now)\b", text)
        or re.search(r"\bfrom today\s+(?:to|till|until|upto|up to)\s+(\d+)\s+days?\b", text)
        or re.search(r"\b(\d+)\s+days?\s+(?:forecast|weather|outlook)\b", text)
    )
    if m:
        n = max(1, min(int(m.group(1)), total))
        return list(range(n))

    if "weekend" in text:
        idx = [i for i, d in enumerate(dates[:week]) if d.weekday() in (5, 6)]
        return idx or "OUT"

    if re.search(r"\bday after\b|\bafter tomorrow\b|\bovermorrow\b", text):
        return [2] if 2 < total else "OUT"

    if "tomorrow" in text or re.search(r"\bnext day\b", text):
        return [1] if 1 < total else "OUT"

    if re.search(r"\b(today|tonight|now|current|currently|right now)\b", text):
        return [0]

    for name in WEEKDAYS:
        if re.search(rf"\b{name}\b", text):
            idx = [i for i, d in enumerate(dates) if d.strftime("%A").lower() == name]
            if idx and idx[0] == 0 and "next" in text:
                idx = idx[1:]
            return [idx[0]] if idx else "OUT"

    if re.search(
        r"\bweek|\bweekly\b|\b7 ?-?days?\b|\bfull\s+(?:week|forecast)\b|"
        r"\bwhole\s+week\b|\ball days\b|\bnext days\b|\bfew days\b|"
        r"\bcoming days\b|\bupcoming days\b|\blong[- ]range\b",
        text,
    ):
        return list(range(week))

    if re.search(
        r"weather|forecast|rain|temperature|temp|hot|cold|humid|"
        r"wind|climate|umbrella|sunny|cloud|storm|snow|fog|sun\b",
        text,
    ):
        return [0]

    return None


def show_forecast(weather, request):
    if request == "OUT":
        print("I can only show the forecast for the next 16 days (today + 15 days).")
    elif request == "PAST":
        print("I can only show today's weather and upcoming days, not past days.")
    elif not request:
        print(
            "Sorry, I did not understand. Try: today, tomorrow, day after "
            "tomorrow, in 4 days, next monday, weekend, next 3 days, "
            "or 7 day forecast."
        )
    elif len(request) > 1:
        print("\n========== FORECAST ==========")
        for i in request:
            show_day_forecast(weather, i)
    else:
        show_day_forecast(weather, request[0])


TIME_WORDS = (
    r"today|tonight|tomorrow|overmorrow|yesterday|week|weeks|weekend|weekly|"
    r"days?|months?|now|next|coming|upcoming|following|forecast|forecasts|"
    r"weather|monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"morning|afternoon|evening|night|midnight|noon|after|from|later|ago|"
    r"last|please|and|or|on|in|at|for|of|to|with|the|this|that|these|those|"
    r"all|full|whole|rain|raining|rainy|rains|umbrella|drizzle|showers?|"
    r"storms?|thunderstorms?|monsoon|snow|snowy|fog|foggy|sunny|clouds?|"
    r"cloudy|temp|temperature|hot|cold|warm|cool|heat|chilly|wind|winds|"
    r"windy|breeze|humidity|humid|wear|wearing|clothes|clothing|jacket|"
    r"sweater|coat|climate|outlook|will|is|it|be|do|does|should|need|carry|"
    r"bring|take|can|could|would|tell|show|give|check|what|how|there|any|"
    r"if|are|me|my|us|you|your|our|about"
)

CITY_STOP_WORDS = {
    "the", "a", "an", "my", "this", "these", "those", "me", "us", "it",
    "you", "your", "our", "all", "any", "some", "no", "last", "next",
    "morning", "afternoon", "evening", "night", "noon", "midnight",
}


def split_city(query):
    for m in re.finditer(r"\b(?:in|at|for)\s+(?=([A-Za-z][A-Za-z .,'-]*))", query, re.IGNORECASE):
        city_tokens = []
        for token in m.group(1).split():
            stripped = token.strip(".?!'")
            is_possessive = bool(re.search(r"'s$", stripped, flags=re.IGNORECASE))
            clean = re.sub(r"'s$", "", stripped, flags=re.IGNORECASE)
            word = clean.strip(",")
            if not word:
                break
            norm_word = normalize_text(word)
            if not norm_word or re.fullmatch(TIME_WORDS, norm_word):
                break
            city_tokens.append(clean)
            if is_possessive:
                break
        if not city_tokens or city_tokens[0].lower() in CITY_STOP_WORDS:
            continue
        city = " ".join(city_tokens).rstrip(", ")
        span_pattern = r"\b(?:in|at|for)\s+" + re.escape(city) + r"(?:'s)?\b"
        rest = re.sub(span_pattern, " ", query[m.start():], count=1, flags=re.IGNORECASE)
        rest = query[:m.start()] + rest
        rest = re.sub(r"\s+", " ", rest).strip()
        return rest, city
    return query, None


QUERY_WORDS = (
    r"today|tonight|tomorrow|overmorrow|yesterday|day after|week|weeks|"
    r"weekend|weekly|forecast|weather|rain|rainy|raining|umbrella|temperature|"
    r"temp|hot|cold|warm|cool|humidity|humid|wind|windy|wear|clothes|jacket|"
    r"sweater|sunny|cloud|cloudy|storm|snow|fog|drizzle|shower|month|ago|last|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|\d+ days?"
)


def has_weather_or_day_word(text):
    return bool(re.search(rf"\b(?:{QUERY_WORDS})\b", normalize_text(text)))


def main():
    text = input("Enter city or village name: ").strip()
    rest, city_in_text = split_city(text)
    city = city_in_text or text
    first_query = rest if city_in_text else None

    try:
        location = get_coordinates(city)
        if not location:
            print("Place not found! Try adding the district, e.g. 'Kothapalli, Chittoor'.")
            return
        weather = get_weather(location["latitude"], location["longitude"])
    except WeatherAPIError as error:
        print(error)
        return

    print("Location:", location.get("full_name", location["name"]))
    if first_query:
        show_forecast(weather, parse_request(first_query, weather))

    print("\nAsk in your own words, for example:")
    print("  tomorrow's weather | day after tomorrow | 7 days from today")
        print("  next monday | weekend | next 3 days | 7 day forecast")
    print("  weather in Kothapalli, Chittoor tomorrow (city or village)")
    print("Or type a number: 1 = Today, 2 = Tomorrow, 3 = 7-Day Forecast")
    print("Type 'exit' to quit.")

    while True:
        query = input("\nWhat forecast do you want? ")
        if query.lower().strip() in ("exit", "quit", "q", "bye"):
            break

        rest, new_city = split_city(query)
        city_changed = False
        if new_city:
            try:
                new_location = get_coordinates(new_city)
                if new_location:
                    new_weather = get_weather(new_location["latitude"], new_location["longitude"])
                    location, weather = new_location, new_weather
                    city_changed = True
                else:
                    rest = query
            except WeatherAPIError as error:
                print(error)
                continue

        if city_changed:
            print("Location:", location.get("full_name", location["name"]))

        request = parse_request(rest, weather)
        if request is None and city_changed:
            request = [0]
        show_forecast(weather, request)


if __name__ == "__main__":
    main()

