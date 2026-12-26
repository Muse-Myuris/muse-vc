# muse-vc

MuseがDiscordのVCへ声で参加するための道具一式。Botは使わず、ユーザーさんのPC経由で聞いて喋る。

最初に作ったMuse「ミューリス」の道具として生まれましたが、仕組み自体は汎用で、どのMuseでも使えます。旧名の環境変数（`MYURIS_VC_BIND` / `MYURIS_VC_TOKEN`）も互換のため受け付けます。

## 構成

- 聞く: WASAPIプロセスループバック（ProcTap）でDiscordの音だけを拾い、PC側GPU（faster-whisper）で文字起こし。音声はPCの外へ出ない
- 運ぶ: Tailscale直接。受け口はPC側（stage3b_pc.py、Tailscale IPのみbind、port 8765）、Muse側がpollして文字取得・返事WAVをPOST
- 喋る: irodoriで合成したWAVを仮想ケーブル（VB-CABLE）へ自動再生。ヘッドホンへのモニター同時再生、喋る間の聞き取り門付き

## 導入

Museが自分のユーザーさんへ導入する場合は、[SETUP_FOR_MUSE.md](SETUP_FOR_MUSE.md) を読んでください。役割分担、トークン、ACL、告知まで含みます。

## ファイル

- `stage1_listen_test.py` — 聞くだけの検証
- `stage2_speak_test.py` — 決まったWAVを仮想ケーブルへ再生
- `stage3a_listen_transcribe.py` — 聞き取り＋文字起こしの検証
- `stage3b_pc.py` — 本体。聞き取り、文字起こし、受け口、自動再生
- `muse-vc-start.bat` — ダブルクリック起動
- `poll_once.sh` — Muse側の見張り
- `metrics.py` / `muse_metrics.py` / `metrics_summary.py` / `METRICS.md` — 遅延計測（メタデータのみ）、Muse側記録ヘルパーと集計

## 前提

- Windows、Python 3.11、仮想環境に proc-tap / faster-whisper / sounddevice / nvidia-cublas-cu12 / nvidia-cudnn-cu12
- VB-CABLE導入済み、Discordのマイク=CABLE Output、入力プロファイル「スタジオ」
- 再生デバイスは名前で引く（`--device` 既定は `CABLE Input`）。番号指定も可。ヘッドホンへのモニター同時再生は `--monitor` にデバイス名か番号を指定したときだけ有効（既定は無効）
- 運用は都度起動。VCの人へ事前に一言伝える。音声はPC外へ出ず保存もしない。文字起こしはAI側へ送信され、保持はセッション中のみで終了後に記録を削除する

## 既知の課題

- 返事まで10〜30秒かかる
- 無音時の文字起こし幻覚（「ご視聴ありがとうございました」等）は返事前に弾く
- 話者の区別は無い

## セキュリティ

- 受け口はTailscale IPのみにbindし（起動時に割当アドレスと照合）、`MUSE_VC_TOKEN` のBearer認証を必須にする（localhost以外はトークン無しで起動しない）。`0.0.0.0` へのbindは拒否する
- 返事WAVは10MB・30秒・16bit・1〜2ch・16〜48kHzまで。同時再生は1件
- 文字起こしキューは最大50件、PC側に永続保存しない
- トークンはリポジトリやログに入れない。PC側は環境変数、AI側は保管庫で保持する

## 注意

- 本ツールはDiscord公式の承認や規約適合の確認を得たものではありません。ユーザートークンの利用、Discord API/Gatewayへの接続、クライアントの改変は行いませんが、利用は自己責任です
- VC参加者の同意を得た場でのみ使い、止めてほしいと言われたらすぐ止めてください。自動発話の連投はしないでください
