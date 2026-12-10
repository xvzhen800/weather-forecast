# Discord 気象庁天気通知ボット

気象庁が公開している天気予報を取得し、Discordの指定チャンネルへ毎朝投稿します。初期設定は「東京地方・今日と明日・毎朝5:55（日本時間）」です。東大本郷キャンパスを固定地点として、今後約15時間の雨量ピークも表示します。

> [!NOTE]
> 気象庁サイト表示用のJSONは、正式なWeb APIとして仕様保証されたものではありません。取得失敗時には処理を失敗させ、GitHub Actions上で確認できるようにしています。

## 1. Discord Webhookを作る

1. Discordで通知先チャンネルの「チャンネルの編集」を開く
2. 「連携サービス」→「ウェブフック」→「新しいウェブフック」を選ぶ
3. 「ウェブフックURLをコピー」を選ぶ

Webhook URLはパスワードと同じ秘密情報です。ソースコードや `.env` にコミットしないでください。

## 2. GitHubへ設定する

このフォルダーをGitHubリポジトリへpushした後、リポジトリの **Settings → Secrets and variables → Actions** を開きます。

### Secret

| 名前 | 値 |
|---|---|
| `DISCORD_WEBHOOK_URL` | 手順1でコピーしたURL |

### Variables（任意）

| 名前 | 初期値 | 説明 |
|---|---:|---|
| `JMA_OFFICE_CODE` | `130000` | 府県予報区コード |
| `JMA_AREA_CODE` | 自動選択 | 一次細分区域コード |
| `JMA_TEMP_AREA_CODE` | 自動選択 | 気温観測地点コード |
| `FORECAST_DAYS` | `2` | 通知する日数（1〜3） |

地域コードは気象庁の[地域定義JSON](https://www.jma.go.jp/bosai/common/const/area.json)で確認できます。例えば東京地方は `JMA_OFFICE_CODE=130000`、`JMA_AREA_CODE=130010`、気温地点の東京は `JMA_TEMP_AREA_CODE=44132` です。

## 3. 動作確認する

GitHubの **Actions → Discordへ毎日の天気予報を通知 → Run workflow** で手動実行します。成功するとDiscordへ次の情報が投稿されます。

- 今日と明日の天気
- 6時間ごとの降水確率
- 最低／最高気温
- 東大本郷キャンパスの予想雨量ピーク
- 風の予報と気象庁の発表時刻

通知の先頭3行には、iPhoneのプッシュ通知だけでも要点が分かるように次の形式で表示します。

```text
🌧️ 雨時々くもり｜14℃ / 12℃
☔ 朝60%・昼60%・夜50%
💧 14–15時｜10–20mm/h
```

以後、毎日5:55ごろ（日本時間）に自動実行されます。GitHub Actionsの混雑状況により、数分以上遅れる場合があります。

## 通知時刻を変える

朝5:55のスケジュールは、[`.github/workflows/daily-weather.yml`](.github/workflows/daily-weather.yml) に `Asia/Tokyo` を明記して設定しています。

| 日本時間 | cron |
|---:|---|
| 5:55 | `55 5 * * *` |
| 6:55 | `55 6 * * *` |
| 7:55 | `55 7 * * *` |

気象庁の予報は通常5時・11時・17時に発表されるため、朝の通知は5時より後がおすすめです。

## ローカルで確認する（Windows PowerShell）

Discordへ投稿せず、生成内容だけを確認できます。

```powershell
python -m pip install -r requirements.txt
$env:DRY_RUN = "true"
$env:JMA_OFFICE_CODE = "130000"
python weather_bot.py
```

実際に投稿する場合は、現在のPowerShellセッションだけにWebhook URLを設定します。

```powershell
Remove-Item Env:DRY_RUN -ErrorAction SilentlyContinue
$env:DISCORD_WEBHOOK_URL = "DiscordでコピーしたWebhook URL"
python weather_bot.py
```

テストはネットワーク接続なしで実行できます。

```powershell
python -m unittest discover -s tests -v
```

## データ出典

- [気象庁 天気予報](https://www.jma.go.jp/bosai/forecast/)
- [気象庁 今後の雨](https://www.jma.go.jp/bosai/kaikotan/)
- Discordへの投稿には[Webhook](https://docs.discord.com/developers/resources/webhook)を利用
