# Changelog

## Unreleased

- 遅延計測を追加（発話〜再生の区間イベント、メタデータのみ、上限付きリングバッファ＋`GET /metrics`、集計スクリプト）。既存の応答・キュー動作は不変

## v0.1.0 - 2026-12-20

- bind先を実際のTailscale割当アドレスと照合し、一致しなければ起動を拒否
- 発話バッファに最大60秒の上限（超過分は分割して文字起こし）
- HTTP同時接続数を8に制限。文字起こしは単一ワーカー＋有界キュー、再生も単一ワーカー化
- `/reply` は検証後に202（受付）、再生中・キュー満杯は409、形式不正・短読込は400を返すよう変更
- WAV検証を強化（空データ、ヘッダーと実データ長の不一致を拒否）
- BATをサンプル化し、トークン等はgitignore対象の `muse-vc.local.bat` から読む形に変更。フォルダは `%~dp0` 基準
- `.gitignore` を追加
- SETUP_FOR_MUSE.md にAPI仕様、トラブルシュート表、保持方針の既定値を追加
- BAT名を `muse-vc-start.bat` へ変更。環境変数を `MUSE_VC_BIND` / `MUSE_VC_TOKEN` へ改名（旧 `MYURIS_VC_*` も互換で受付）
- `requirements-lock.txt`（動作確認済み環境の全依存固定、pip-auditで既知脆弱性なし）を追加
- MITライセンスを追加

## 2026-12-20

- リポジトリ名を myuris-vc から muse-vc へ変更。環境変数名 `MYURIS_VC_*` は互換のため維持
- 再生デバイスを名前解決に変更（`--device` 既定 `CABLE Input`、`--monitor` 既定無効）
- `SETUP_FOR_MUSE.md`（Muse向け導入手順）を追加
- Bearer認証必須化（localhost以外はトークン無しで起動しない、`0.0.0.0` bind拒否）
- WAV制限（10MB・30秒・16bit・1〜2ch・16〜48kHz）、同時再生1件、文字キュー最大50件、HTTPタイムアウト
- `requirements.txt` を追加
- 文字起こしの保持方針を「セッション中のみ、終了後に記録を削除」と決定
