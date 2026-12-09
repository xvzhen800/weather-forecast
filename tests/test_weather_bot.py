import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from weather_bot import (
    Config,
    ForecastError,
    RainPeak,
    _precipitation_summary,
    _rain_level_from_rgba,
    build_payload,
    fetch_rain_peak,
)


JST = timezone(timedelta(hours=9))


SAMPLE = [
    {
        "publishingOffice": "気象庁",
        "reportDatetime": "2026-12-09T05:00:00+09:00",
        "timeSeries": [
            {
                "timeDefines": [
                    "2026-12-09T05:00:00+09:00",
                    "2026-12-10T00:00:00+09:00",
                ],
                "areas": [
                    {
                        "area": {"name": "東京地方", "code": "130010"},
                        "weatherCodes": ["302", "101"],
                        "weathers": ["雨　時々　くもり", "晴れ"],
                        "winds": ["北の風", "南の風"],
                    }
                ],
            },
            {
                "timeDefines": [
                    "2026-12-09T06:00:00+09:00",
                    "2026-12-09T12:00:00+09:00",
                    "2026-12-09T18:00:00+09:00",
                    "2026-12-10T00:00:00+09:00",
                ],
                "areas": [
                    {
                        "area": {"name": "東京地方", "code": "130010"},
                        "pops": ["60", "40", "50", "10"],
                    }
                ],
            },
            {
                "timeDefines": [
                    "2026-12-09T09:00:00+09:00",
                    "2026-12-09T00:00:00+09:00",
                    "2026-12-10T00:00:00+09:00",
                    "2026-12-10T09:00:00+09:00",
                ],
                "areas": [
                    {
                        "area": {"name": "東京", "code": "44132"},
                        "temps": ["12", "14", "8", "10"],
                    }
                ],
            },
        ],
    }
]


class BuildPayloadTests(unittest.TestCase):
    def test_builds_two_day_discord_embed(self):
        peak = RainPeak(
            start=datetime(2026, 12, 9, 14, tzinfo=JST),
            end=datetime(2026, 12, 9, 15, tzinfo=JST),
            amount="10–20mm/h",
        )
        payload = build_payload(SAMPLE, Config(webhook_url=None), peak)

        embed = payload["embeds"][0]
        self.assertEqual(embed["title"], "東京地方の天気予報")
        self.assertEqual(len(embed["fields"]), 2)
        self.assertIn("06–12時 60%", embed["fields"][0]["value"])
        self.assertIn("最低12℃ / 最高14℃", embed["fields"][0]["value"])
        self.assertEqual(
            payload["content"],
            "🌧️ 雨 時々 くもり｜14℃ / 12℃\n"
            "☔ 朝60%・昼40%・夜50%\n"
            "💧 14–15時｜10–20mm/h",
        )
        self.assertEqual(payload["allowed_mentions"], {"parse": []})

    def test_selects_configured_area(self):
        second_area = {
            "area": {"name": "伊豆諸島北部", "code": "130020"},
            "weatherCodes": ["101", "101"],
            "weathers": ["晴れ", "晴れ"],
            "winds": ["西の風", "西の風"],
        }
        sample = [{**SAMPLE[0], "timeSeries": [dict(item) for item in SAMPLE[0]["timeSeries"]]}]
        for series in sample[0]["timeSeries"][:2]:
            series["areas"] = list(series["areas"])
        sample[0]["timeSeries"][0]["areas"].append(second_area)
        sample[0]["timeSeries"][1]["areas"].append(
            {
                "area": {"name": "伊豆諸島北部", "code": "130020"},
                "pops": ["10", "20", "30", "40"],
            }
        )

        payload = build_payload(sample, Config(webhook_url=None, area_code="130020"))
        self.assertEqual(payload["embeds"][0]["title"], "伊豆諸島北部の天気予報")

    def test_rejects_unknown_area(self):
        with self.assertRaises(ForecastError):
            build_payload(SAMPLE, Config(webhook_url=None, area_code="999999"))

    def test_umbrella_changes_with_highest_probability(self):
        periods = [
            (datetime(2026, 12, 9, 6, tzinfo=JST), 20),
            (datetime(2026, 12, 9, 12, tzinfo=JST), 40),
            (datetime(2026, 12, 9, 18, tzinfo=JST), 30),
        ]
        self.assertEqual(_precipitation_summary(periods), "☂️ 朝20%・昼40%・夜30%")

    def test_rain_palette_and_transparency(self):
        self.assertEqual(_rain_level_from_rgba((0, 65, 255, 255)), (4, "10–20mm/h"))
        self.assertEqual(_rain_level_from_rgba((0, 0, 0, 0)), (0, None))

    def test_no_rain_peak_summary(self):
        self.assertEqual(RainPeak().summary(), "💧 ピークなし")

    def test_rain_peak_groups_consecutive_maximum_hours(self):
        frames = [
            {
                "basetime": "20261208210000",
                "validtime": validtime,
                "member": "none",
                "elements": ["rasrf"],
            }
            for validtime in (
                "20261208220000",
                "20261208230000",
                "20261209000000",
            )
        ]
        now = datetime(2026, 12, 8, 21, tzinfo=timezone.utc)
        with patch("weather_bot.fetch_json", return_value=frames), patch(
            "weather_bot._rain_level_for_frame",
            side_effect=[(2, "1–5mm/h"), (4, "10–20mm/h"), (4, "10–20mm/h")],
        ):
            peak = fetch_rain_peak("test-agent", now=now)

        self.assertEqual(peak.summary(), "💧 7–9時｜10–20mm/h")


if __name__ == "__main__":
    unittest.main()
