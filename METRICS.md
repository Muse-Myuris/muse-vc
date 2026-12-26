# 遅延計測（metrics）

返事までの遅延がどこで生じているかを、区間ごとに分けて測るための計測です。
計測はメタデータのみで、音声・文字起こし本文・応答本文・認証情報は記録しません。

## PC側イベント（stage3b_pc.py）

コンソールへ `[metrics] {JSON}` 形式で出力し、同じ内容を上限付きリングバッファ
（既定1000件、`--metrics-buffer` で変更、`--no-metrics-console` でコンソール出力のみ停止）
に保持します。認証付きで `GET /metrics` からも取得できます。

| event | 意味 |
|---|---|
| `speech_start` | 発話開始（閾値を超えた時点。idは区間確定時に付与） |
| `speech_end` | 発話区間確定（`reason`: `silence` / `chunk`） |
| `transcribe_start` | 文字起こし開始 |
| `transcribe_done` | 文字起こし完了 |
| `transcribe_error` | 文字起こし失敗（`error_type` は例外クラス名のみ） |
| `transcribe_dropped` | 文字起こし待ち行列が満杯で破棄（`dropped` は累計） |
| `pending_ready` | Museが取得できる状態になった |
| `pending_fetched` | `/pending` で取得された |
| `reply_accepted` | `/reply` を受け付けた |
| `playback_start` / `playback_end` | 再生開始 / 終了 |
| `playback_error` | 再生失敗（`error_type` は例外クラス名のみ） |

各イベントは `utterance_id`（発話の相関ID）、`mono_ns`（単調時計）、
`utc` / `utc_iso`（UTC時刻）を持ちます。`/pending` の各itemにも
`utterance_id`、`speech_start_ts`、`speech_end_ts` が追加されます
（既存の `id` / `text` / `ts` は従来どおり）。`/reply` へ
`X-Utterance-Id` ヘッダーを付けると、再生イベントも同じIDで結び付きます。

## Muse側イベント

Muse側で記録する場合は、同じJSON形式（1行1イベント）で次を残してください。

| event | 意味 |
|---|---|
| `muse_fetch` | 発言を取得した |
| `muse_generate_start` / `muse_generate_done` | 応答生成開始 / 完了 |
| `muse_tts_done` | 音声合成完了 |
| `muse_reply_post_start` / `muse_reply_post_done` | `/reply` POST開始 / 完了 |

`source` は `"muse"`、`utterance_id` は取得したitemのものをそのまま使います。

## 集計

PC側コンソールログとClaude側記録を合わせて集計します。

```bash
python metrics_summary.py pc.log muse.log
# または GET /metrics のJSONをそのまま渡す
curl -H "Authorization: Bearer $TOKEN" http://<PCのTailscale IP>:8765/metrics | python metrics_summary.py
```

区間ごとに件数・中央値・p90・最大値を出します。プロセスをまたぐ区間は
UTC時刻差のため、PCとClaude側の時計ずれの影響を受ける参考値です。

実機測定の目安は20〜30発話（短い発話／長めの発話、連続発話／間が空く発話を含む）。
件数が足りない場合は、その制約を記録してください。
