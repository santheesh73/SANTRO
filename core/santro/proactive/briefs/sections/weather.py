"""``weather``: today's (or, in the evening brief, tomorrow's) forecast from Open-Meteo.

Free and keyless. It needs a location: ``[user] latitude``/``longitude``, or ``[user] city``
(looked up once with Open-Meteo's geocoding and remembered). Without either it's skipped, so
no request is made.
"""

from __future__ import annotations

from typing import Any

import httpx

from santro.proactive.briefs.sections._util import day_word, speakable
from santro.proactive.sdk import BriefContext, BriefSection

FORECAST = "https://api.open-meteo.com/v1/forecast"
GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
TIMEOUT_S = 10.0

# WMO weather interpretation codes (Open-Meteo docs).
CODES: dict[int, str] = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "fog",
    51: "light drizzle",
    53: "drizzle",
    55: "heavy drizzle",
    56: "freezing drizzle",
    57: "freezing drizzle",
    61: "light rain",
    63: "rain",
    65: "heavy rain",
    66: "freezing rain",
    67: "freezing rain",
    71: "light snow",
    73: "snow",
    75: "heavy snow",
    77: "snow grains",
    80: "rain showers",
    81: "rain showers",
    82: "violent rain showers",
    85: "snow showers",
    86: "snow showers",
    95: "thunderstorms",
    96: "thunderstorms with hail",
    99: "thunderstorms with hail",
}


def describe(code: int | None) -> str:
    return CODES.get(code if code is not None else -1, "mixed weather")


async def location(ctx: BriefContext) -> tuple[float, float, str] | None:
    user = ctx.settings.user
    if user.latitude is not None and user.longitude is not None:
        return user.latitude, user.longitude, user.city or "your location"
    if not user.city:
        return None
    cached = await ctx.state.get("geocode")
    if isinstance(cached, dict) and cached.get("city") == user.city:
        return float(cached["lat"]), float(cached["lon"]), user.city
    response = await ctx.http.get(
        GEOCODE, params={"name": user.city, "count": 1}, timeout=TIMEOUT_S
    )
    response.raise_for_status()
    results = response.json().get("results") or []
    if not results:
        ctx.log.info("brief.weather_unknown_city", city=user.city)
        return None
    lat, lon = float(results[0]["latitude"]), float(results[0]["longitude"])
    await ctx.state.set("geocode", {"city": user.city, "lat": lat, "lon": lon})
    return lat, lon, user.city


async def build(ctx: BriefContext) -> BriefSection | None:
    try:
        where = await location(ctx)
        if where is None:
            return None
        lat, lon, place = where
        response = await ctx.http.get(
            FORECAST,
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,weather_code",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                "precipitation_probability_max",
                "timezone": ctx.settings.user.timezone,
                "forecast_days": 2,
            },
            timeout=TIMEOUT_S,
        )
        response.raise_for_status()
        data: dict[str, Any] = response.json()
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        ctx.log.info("brief.weather_unavailable", error=type(exc).__name__)
        return None
    daily = data.get("daily") or {}
    index = 0 if ctx.kind == "morning" else 1
    try:
        high = round(float(daily["temperature_2m_max"][index]))
        low = round(float(daily["temperature_2m_min"][index]))
        code = int(daily["weather_code"][index])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    rain_values = daily.get("precipitation_probability_max") or []
    rain = rain_values[index] if index < len(rain_values) else None
    sky = describe(code)
    lines = [f"{sky.capitalize()}, {low}–{high} °C"]
    current = data.get("current") or {}
    if ctx.kind == "morning" and current.get("temperature_2m") is not None:
        lines.insert(0, f"Now {round(float(current['temperature_2m']))} °C in {place}")
    if rain is not None:
        lines.append(f"{int(rain)}% chance of rain")
    umbrella = " Take an umbrella." if rain is not None and rain >= 50 else ""
    spoken = speakable(f"{sky.capitalize()} {day_word(ctx)}, up to {high} degrees.{umbrella}")
    return BriefSection(name="weather", title="Weather", lines=lines, speakable=spoken)
