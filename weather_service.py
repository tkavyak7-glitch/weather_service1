
import requests
import time

_weather_cache = {}
CACHE_DURATION = 600  # 10 minutes

def get_weather(latitude, longitude):
    cache_key = (round(latitude, 2), round(longitude, 2))

    # Check cache
    if cache_key in _weather_cache:
        saved_time, data = _weather_cache[cache_key]
        if time.time() - saved_time < CACHE_DURATION:
            return data

    url = "https://api.open-meteo.com/v1/forecast"

    params = {
        "latitude": latitude,
        "longitude": longitude,
        "current": "temperature_2m,relative_humidity_2m",
        "timezone": "auto"
    }

    for attempt in range(3):
        try:
            response = requests.get(
                url, params=params, timeout=15
            )

            if response.status_code == 429:
                wait = int(response.headers.get("Retry-After", 5))
                time.sleep(min(wait, 60))
                continue

            response.raise_for_status()
            data = response.json()

            _weather_cache[cache_key] = (time.time(), data)
            return data

        except requests.RequestException as error:
            if attempt == 2:
                print("Weather API error:", error)
                return None

            time.sleep(2 ** attempt)

    return None
