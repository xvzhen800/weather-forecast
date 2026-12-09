"""気象庁の天気予報を Discord Webhook に投稿する。"""

from __future__ import annotations

import json
import io
import math
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from PIL import Image, UnidentifiedImageError

# Windowsの標準PythonにはIANAタイムゾーンDBがない場合があるため、
# 夏時間のない日本標準時を固定オフセットで表す。
JST = timezone(timedelta(hours=9), "JST")
JMA_FORECAST_URL = "https://www.jma.go.jp/bosai/forecast/data/forecast/{office_code}.json"
JMA_PAGE_URL = "https://www.jma.go.jp/bosai/forecast/"
JMA_RAIN_TIMES_URL = "https://www.jma.go.jp/bosai/jmatile/data/rasrf/targetTimes.json"
JMA_RAIN_TILE_URL = (
    "https://www.jma.go.jp/bosai/jmatile/data/rasrf/"
    "{basetime}/{member}/{validtime}/surf/rasrf/{zoom}/{x}/{y}.png"
)
HONGO_LATITUDE = 35.7126
HONGO_LONGITUDE = 139.7610
RAIN_TILE_ZOOM = 10

# 気象庁「今後の雨」の配色と1時間雨量の範囲。
RAIN_LEVELS = {
    (242, 242, 255): (1, "0–1mm/h"),
    (160, 210, 255): (2, "1–5mm/h"),
    (33, 140, 255): (3, "5–10mm/h"),
    (0, 65, 255): (4, "10–20mm/h"),
    (250, 245, 0): (5, "20–30mm/h"),
    (255, 153, 0): (6, "30–50mm/h"),
    (255, 40, 0): (7, "50–80mm/h"),
    (180, 0, 104): (8, "80mm/h以上"),
}


class ConfigurationError(ValueError):
    """設定値が不足または不正なときのエラー。"""


class ForecastError(RuntimeError):
    """予報データを解釈できないときのエラー。"""


@dataclass(frozen=True)
class RainPeak:
    """本郷キャンパスの予想1時間雨量のピーク。"""

    start: datetime | None = None
    end: datetime | None = None
    amount: str | None = None
    available: bool = True

    @classmethod
    def unavailable(cls) -> "RainPeak":
        return cls(available=False)

    def summary(self) -> str:
        if not self.available:
            return "💧 取得できず"
        if self.start is None or self.end is None or self.amount is None:
            return "💧 ピークなし"
        return f"💧 {_time_range(self.start, self.end)}｜{self.amount}"


@dataclass(frozen=True)
class Config:
    webhook_url: str | None
    office_code: str = "130000"
    area_code: str | None = None
    temp_area_code: str | None = None
    forecast_days: int = 2
    dry_run: bool = False
    user_agent: str = "jma-discord-weather-bot/1.0"

    @classmethod
    def from_env(cls) -> "Config":
        days_raw = os.getenv("FORECAST_DAYS", "2")
        try:
            days = int(days_raw)
        except ValueError as exc:
            raise ConfigurationError("FORECAST_DAYS は整数で指定してください") from exc
        if not 1 <= days <= 3:
            raise ConfigurationError("FORECAST_DAYS は 1〜3 の範囲で指定してください")

        dry_run = os.getenv("DRY_RUN", "").lower() in {"1", "true", "yes"}
        webhook_url = os.getenv("DISCORD_WEBHOOK_URL")
        if not dry_run and not webhook_url:
            raise ConfigurationError("DISCORD_WEBHOOK_URL が設定されていません")
        if webhook_url and not webhook_url.startswith("https://"):
            raise ConfigurationError("DISCORD_WEBHOOK_URL は https:// で始まる必要があります")

        return cls(
            webhook_url=webhook_url,
            office_code=os.getenv("JMA_OFFICE_CODE", "130000"),
            area_code=os.getenv("JMA_AREA_CODE") or None,
            temp_area_code=os.getenv("JMA_TEMP_AREA_CODE") or None,
            forecast_days=days,
            dry_run=dry_run,
            user_agent=os.getenv("JMA_USER_AGENT", "jma-discord-weather-bot/1.0"),
        )


def fetch_json(url: str, user_agent: str) -> Any:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": user_agent, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise ForecastError("気象庁の予報データを取得できませんでした") from exc


def fetch_bytes(url: str, user_agent: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read()
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ForecastError("気象庁の雨量データを取得できませんでした") from exc


def _jma_timestamp(value: str) -> datetime:
    return datetime.strptime(value, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def _tile_point(latitude: float, longitude: float, zoom: int) -> tuple[int, int, int, int]:
    scale = 2**zoom
    x_value = (longitude + 180.0) / 360.0 * scale
    y_value = (
        1.0 - math.asinh(math.tan(math.radians(latitude))) / math.pi
    ) / 2.0 * scale
    tile_x, tile_y = int(x_value), int(y_value)
    pixel_x = min(255, max(0, int((x_value - tile_x) * 256)))
    pixel_y = min(255, max(0, int((y_value - tile_y) * 256)))
    return tile_x, tile_y, pixel_x, pixel_y


def _rain_level_from_rgba(pixel: tuple[int, int, int, int]) -> tuple[int, str | None]:
    red, green, blue, alpha = pixel
    if alpha < 128:
        return 0, None
    for color, value in RAIN_LEVELS.items():
        if all(abs(component - expected) <= 6 for component, expected in zip((red, green, blue), color)):
            return value
    raise ForecastError(f"未対応の雨量タイル色です: RGB({red}, {green}, {blue})")


def _rain_level_for_frame(frame: dict[str, Any], user_agent: str) -> tuple[int, str | None]:
    tile_x, tile_y, pixel_x, pixel_y = _tile_point(
        HONGO_LATITUDE, HONGO_LONGITUDE, RAIN_TILE_ZOOM
    )
    url = JMA_RAIN_TILE_URL.format(
        basetime=frame["basetime"],
        member=frame["member"],
        validtime=frame["validtime"],
        zoom=RAIN_TILE_ZOOM,
        x=tile_x,
        y=tile_y,
    )
    image_data = fetch_bytes(url, user_agent)
    try:
        with Image.open(io.BytesIO(image_data)) as image:
            pixel = image.convert("RGBA").getpixel((pixel_x, pixel_y))
    except (UnidentifiedImageError, OSError) as exc:
        raise ForecastError("気象庁の雨量タイルを読み取れませんでした") from exc
    return _rain_level_from_rgba(pixel)


def fetch_rain_peak(user_agent: str, now: datetime | None = None) -> RainPeak:
    """本郷キャンパスの今後約15時間で最大となる1時間雨量を返す。"""
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    horizon = now_utc + timedelta(hours=15, minutes=30)
    raw_frames = fetch_json(JMA_RAIN_TIMES_URL, user_agent)
    if not isinstance(raw_frames, list):
        raise ForecastError("気象庁の雨量時刻データの形式が想定と異なります")

    # 同じ予報時刻が重複する場合、6時間先までの速報版（immed）を優先する。
    by_validtime: dict[str, dict[str, Any]] = {}
    for frame in raw_frames:
        if "rasrf" not in frame.get("elements", []):
            continue
        valid = _jma_timestamp(frame["validtime"])
        if not now_utc < valid <= horizon:
            continue
        key = frame["validtime"]
        current = by_validtime.get(key)
        if current is None or frame.get("member") == "immed":
            by_validtime[key] = frame

    frames = sorted(by_validtime.values(), key=lambda item: item["validtime"])
    if not frames:
        raise ForecastError("利用できる将来の雨量予測がありません")

    predictions: list[tuple[datetime, int, str | None]] = []
    for frame in frames:
        level, amount = _rain_level_for_frame(frame, user_agent)
        predictions.append((_jma_timestamp(frame["validtime"]).astimezone(JST), level, amount))

    highest = max(level for _, level, _ in predictions)
    if highest == 0:
        return RainPeak()

    peak_frames = [item for item in predictions if item[1] == highest]
    first_end, _, amount = peak_frames[0]
    peak_start = first_end - timedelta(hours=1)
    peak_end = first_end
    for next_end, _, _ in peak_frames[1:]:
        next_start = next_end - timedelta(hours=1)
        if next_start == peak_end:
            peak_end = next_end
        else:
            break
    return RainPeak(start=peak_start, end=peak_end, amount=amount)


def _find_area(series: dict[str, Any], area_code: str | None) -> dict[str, Any]:
    areas = series.get("areas", [])
    if not areas:
        raise ForecastError("予報データに地域情報がありません")
    if area_code is None:
        return areas[0]
    for area in areas:
        if area.get("area", {}).get("code") == area_code:
            return area
    available = ", ".join(
        f"{area.get('area', {}).get('name', '?')}({area.get('area', {}).get('code', '?')})"
        for area in areas
    )
    raise ForecastError(f"地域コード {area_code} が見つかりません。選択肢: {available}")


def _date_key(value: str) -> str:
    return datetime.fromisoformat(value).astimezone(JST).date().isoformat()


def _display_date(value: str) -> str:
    dt = datetime.fromisoformat(value).astimezone(JST)
    weekdays = "月火水木金土日"
    return f"{dt.month}/{dt.day}（{weekdays[dt.weekday()]}）"


def _time_range(start: datetime, end: datetime) -> str:
    if start.minute == 0 and end.minute == 0:
        return f"{start.hour}–{end.hour}時"
    return f"{start.hour}:{start.minute:02d}–{end.hour}:{end.minute:02d}"


def _weather_emoji(code: str, weather: str = "") -> str:
    if "雷" in weather:
        return "⛈️"
    return {
        "1": "☀️",
        "2": "☁️",
        "3": "🌧️",
        "4": "❄️",
    }.get(code[:1], "🌤️")


def _precipitation_values(
    series: dict[str, Any], area_code: str
) -> dict[str, list[tuple[datetime, int]]]:
    area = _find_area(series, area_code)
    by_date: dict[str, list[tuple[datetime, int]]] = {}
    for time_value, probability in zip(series.get("timeDefines", []), area.get("pops", [])):
        if probability == "":
            continue
        dt = datetime.fromisoformat(time_value).astimezone(JST)
        by_date.setdefault(dt.date().isoformat(), []).append((dt, int(probability)))
    return by_date


def _precipitation_lines(values: dict[str, list[tuple[datetime, int]]]) -> dict[str, str]:
    result: dict[str, str] = {}
    for date, periods in values.items():
        labels = []
        for dt, probability in periods:
            end_hour = (dt.hour + 6) % 24
            labels.append(f"{dt.hour:02d}–{end_hour:02d}時 {probability}%")
        result[date] = " / ".join(labels)
    return result


def _precipitation_summary(periods: list[tuple[datetime, int]]) -> str:
    names = {6: "朝", 12: "昼", 18: "夜"}
    selected = [(names[dt.hour], probability) for dt, probability in periods if dt.hour in names]
    if not selected:
        return "🌂 予報なし"
    maximum = max(probability for _, probability in selected)
    umbrella = "🌂" if maximum <= 20 else "☂️" if maximum <= 50 else "☔"
    values = "・".join(f"{name}{probability}%" for name, probability in selected)
    return f"{umbrella} {values}"


def _temperature_values(
    series: dict[str, Any], area_code: str | None
) -> dict[str, tuple[int, int]]:
    area = _find_area(series, area_code)
    by_date: dict[str, list[int]] = {}
    for time_value, temperature in zip(series.get("timeDefines", []), area.get("temps", [])):
        if temperature == "":
            continue
        by_date.setdefault(_date_key(time_value), []).append(int(temperature))

    result: dict[str, tuple[int, int]] = {}
    for date, values in by_date.items():
        result[date] = (min(values), max(values))
    return result


def _temperature_detail(value: tuple[int, int]) -> str:
    minimum, maximum = value
    if minimum == maximum:
        return f"{maximum}℃"
    return f"最低{minimum}℃ / 最高{maximum}℃"


def build_payload(
    forecast_data: Any, config: Config, rain_peak: RainPeak | None = None
) -> dict[str, Any]:
    if not isinstance(forecast_data, list) or not forecast_data:
        raise ForecastError("予報データの形式が想定と異なります")
    short = forecast_data[0]
    series = short.get("timeSeries", [])
    if len(series) < 3:
        raise ForecastError("予報データの項目が不足しています")

    weather_series = series[0]
    weather_area = _find_area(weather_series, config.area_code)
    selected_area_code = weather_area["area"]["code"]
    precipitation_values = _precipitation_values(series[1], selected_area_code)
    precipitation = _precipitation_lines(precipitation_values)
    temperatures = _temperature_values(series[2], config.temp_area_code)
    rain_peak = rain_peak or RainPeak.unavailable()

    fields: list[dict[str, Any]] = []
    time_values = weather_series.get("timeDefines", [])
    weather_values = weather_area.get("weathers", [])
    weather_codes = weather_area.get("weatherCodes", [])
    winds = weather_area.get("winds", [])

    for index, (time_value, weather) in enumerate(zip(time_values, weather_values)):
        if index >= config.forecast_days:
            break
        date = _date_key(time_value)
        code = weather_codes[index] if index < len(weather_codes) else ""
        normalized_weather = weather.replace("　", " ")
        lines = [f"{_weather_emoji(code, weather)} **{normalized_weather}**"]
        if date in precipitation:
            lines.append(f"☔ 降水確率: {precipitation[date]}")
        if date in temperatures:
            lines.append(f"🌡️ 気温: {_temperature_detail(temperatures[date])}")
        if index == 0:
            lines.append(f"{rain_peak.summary()}（本郷キャンパス）")
        if index < len(winds) and winds[index]:
            lines.append(f"💨 風: {winds[index].replace('　', ' ')}")
        fields.append(
            {
                "name": _display_date(time_value),
                "value": "\n".join(lines)[:1024],
                "inline": False,
            }
        )

    if not fields:
        raise ForecastError("表示できる予報がありません")

    report_time = datetime.fromisoformat(short["reportDatetime"]).astimezone(JST)
    area_name = weather_area["area"]["name"]
    today_value = weather_values[0].replace("　", " ")
    today_code = weather_codes[0] if weather_codes else ""
    today_date = _date_key(time_values[0])
    if today_date in temperatures:
        minimum, maximum = temperatures[today_date]
        temperature_summary = (
            f"{maximum}℃" if minimum == maximum else f"{maximum}℃ / {minimum}℃"
        )
        first_line = f"{_weather_emoji(today_code, weather_values[0])} {today_value}｜{temperature_summary}"
    else:
        first_line = f"{_weather_emoji(today_code, weather_values[0])} {today_value}"
    second_line = _precipitation_summary(precipitation_values.get(today_date, []))
    content = "\n".join((first_line, second_line, rain_peak.summary()))
    return {
        "username": "気象庁 天気予報",
        "content": content,
        "allowed_mentions": {"parse": []},
        "embeds": [
            {
                "title": f"{area_name}の天気予報",
                "url": JMA_PAGE_URL,
                "description": "気象庁が発表した予報をお知らせします。",
                "color": 0x3498DB,
                "fields": fields,
                "footer": {
                    "text": (
                        f"出典: 気象庁（{short.get('publishingOffice', '気象庁')}） | "
                        f"{report_time:%Y/%m/%d %H:%M}発表"
                    )
                },
            }
        ],
    }


def post_discord(webhook_url: str, payload: dict[str, Any]) -> None:
    separator = "&" if "?" in webhook_url else "?"
    url = f"{webhook_url}{separator}wait=true"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "jma-discord-weather-bot/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            if response.status not in {200, 204}:
                raise RuntimeError(f"Discord API returned HTTP {response.status}")
    except urllib.error.HTTPError as exc:
        # Webhook URL（秘密情報）を例外メッセージへ含めない。
        raise RuntimeError(f"Discordへの投稿に失敗しました（HTTP {exc.code}）") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError("Discordへの接続に失敗しました") from exc


def main() -> int:
    # Windows PowerShellの既定エンコーディング（cp932）でも絵文字を出力できるようにする。
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        config = Config.from_env()
        forecast_url = JMA_FORECAST_URL.format(
            office_code=urllib.parse.quote(config.office_code, safe="")
        )
        forecast_data = fetch_json(forecast_url, config.user_agent)
        try:
            rain_peak = fetch_rain_peak(config.user_agent)
        except ForecastError as exc:
            # 雨量データだけが失敗しても、毎日の天気通知は継続する。
            print(f"警告: {exc}", file=sys.stderr)
            rain_peak = RainPeak.unavailable()
        payload = build_payload(forecast_data, config, rain_peak)
        if config.dry_run:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            assert config.webhook_url is not None
            post_discord(config.webhook_url, payload)
            print("天気予報をDiscordへ投稿しました")
        return 0
    except (ConfigurationError, ForecastError, RuntimeError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
