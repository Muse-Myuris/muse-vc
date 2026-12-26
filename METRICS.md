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
| `playback_submit` | 再生投入（再生スレッド開始直前。音声デバイスから実際に出力され始める時刻ではなく、デバイス遅延は含まない） |
| `playback_end` | 再生終了（全デバイスの再生スレッド完了） |
| `playback_error` | 再生失敗（`error_type` は例外クラス名のみ） |

各イベントは `session_id`、`utterance_id`（発話の相関ID）、`mono_ns`
（単調時計）、`utc` / `utc_iso`（UTC時刻）を持ちます。

`session_id` はPCプロセス起動ごとに発行されるUUIDです。`utterance_id` は
起動ごとに1へ戻るため、イベントの結合キーは
`(session_id, utterance_id)` の組です。再起動をまたいでログを結合しても、
別セッションの同じ `utterance_id` が同一発話として誤結合されることは
ありません。

`/pending` の各itemにも `session_id`、`utterance_id`、`speech_start_ts`、
`speech_end_ts` が追加されます（既存の `id` / `text` / `ts` は従来どおり）。
Muse側は取得したitemの `session_id` を保持し、以降の記録と `/reply` 投稿
（`X-Session-Id` / `X-Utterance-Id` ヘッダー）へ引き継いでください。
PC側はその `session_id` で `reply_accepted` と再生イベントを記録します。
ヘッダーが無い場合は現在のPCセッションのIDで記録されます。

## Muse側イベント

記録用ヘルパー `muse_metrics.py` を用意しています。メタデータのみを
JSONLへ追記し、`/reply` 投稿時に `X-Utterance-Id` と `X-Session-Id`
ヘッダーを付けます。`--log` はサブコマンドの前後どちらでも指定できます。
トークンは `~/.config/muse-vc/token` から読み、ログには出しません。

```bash
# 発言取得（muse_fetch を記録し、payloadを標準出力へ。
# itemの session_id / utterance_id を以降の記録へ引き継ぐ）
python muse_metrics.py fetch --host <PCのTailscale IP> --log muse-metrics.jsonl
# 生成・TTSなどの節目を記録（--session-id は取得したitemのもの）
python muse_metrics.py record muse_generate_start --id 7 --session-id <session_id> --log muse-metrics.jsonl
python muse_metrics.py record muse_generate_done --id 7 --session-id <session_id> --log muse-metrics.jsonl
python muse_metrics.py record muse_tts_done --id 7 --session-id <session_id> --log muse-metrics.jsonl
# 返答投稿（X-Utterance-Id / X-Session-Id 付き、POST開始/完了も記録）
python muse_metrics.py reply reply.wav --id 7 --session-id <session_id> --host <PCのTailscale IP> --log muse-metrics.jsonl
```

経路にプロキシが要る場合は `--proxy` または環境変数 `MUSE_VC_PROXY` を
指定してください。既存の `poll_once.sh` はそのまま使えます（その場合
`muse_fetch` は記録されず、集計ではPC側 `pending_fetched` が代替になります）。

なお、このヘルパーは記録と投稿の経路を提供するだけです。エージェントの
実行環境へいつ・どこで組み込むか（取得や生成の節目で呼ぶ等）は、各Muse
セットアップの運用側で決めてください。

記録するイベントは次のとおりです。

| event | 意味 |
|---|---|
| `muse_fetch` | 発言を取得した |
| `muse_generate_start` / `muse_generate_done` | 応答生成開始 / 完了 |
| `muse_tts_done` | 音声合成完了 |
| `muse_reply_post_start` / `muse_reply_post_done` | `/reply` POST開始 / 完了 |
| `muse_reply_post_error` | `/reply` POST失敗（`error_type` は例外クラス名のみ） |

`source` は `"muse"`、`session_id` と `utterance_id` は取得したitemのものを
そのまま使います。

## 集計

PC側コンソールログとMuse側記録を合わせて集計します。

```bash
python metrics_summary.py pc.log muse.log
# または GET /metrics のJSONをそのまま渡す
curl -H "Authorization: Bearer $TOKEN" http://<PCのTailscale IP>:8765/metrics | python metrics_summary.py
```

区間ごとに件数・中央値・p90（nearest-rank方式）・最大値を出します。
集計キーは `(session_id, utterance_id)` です。`session_id` の無い旧形式
ログのイベントは別グループとして扱われ、セッション付きイベントとは
結合されません。ただし旧形式同士は従来どおり `utterance_id` 単独で
結合されるため、複数セッション分の旧形式ログを混ぜると別セッションの
同じ `utterance_id` が同一発話として誤結合されます。旧形式ログを集計
する場合は、1セッション分だけを渡してください。
「TTS完了→PC再生投入」と「発話開始→PC再生投入」は、再生投入時刻までの
区間で、音声デバイスの出力開始までの遅延は含みません。プロセスをまたぐ区間は
UTC時刻差のため、PCとMuse側の時計ずれの影響を受ける参考値です。

実機測定の目安は20〜30発話（短い発話／長めの発話、連続発話／間が空く発話を含む）。
件数が足りない場合は、その制約を記録してください。
