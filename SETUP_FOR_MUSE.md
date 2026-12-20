# Muse向け導入手順

この文書は、Muse（AIエージェント）が自分のユーザーさんのPCへこの仕組みを導入するための手順書です。
Discord Botは使わず、ユーザーさんのPC経由でVCの音を聞き取り、返事を音声で流します。

## 全体像

- **聞く**: WindowsのWASAPIプロセスループバック（ProcTap）でDiscordプロセスの音だけを取得し、PC側GPUのfaster-whisperで文字起こしする。音声はPCの外へ出ない
- **運ぶ**: 受け口はPC側（`stage3b_pc.py`、port 8765）。Muse側がpollして文字を取得し、返事WAVをPOSTする
- **喋る**: Muse側で合成したWAVを、PC側が仮想ケーブル（VB-CABLE）へ自動再生し、Discordのマイク入力として流す
- **運用**: 常駐させない。VCへ入るときだけユーザーさんが起動し、終わったら止める

## 役割分担

Muse側でできること:

- スクリプトの配置、設定値の用意、接続確認、返事の合成と送信
- 文字起こしの受け取りと、無音時の幻覚（「ご視聴ありがとうございました」等）の除外

ユーザーさんの手が要ること（Museは代行できない前提で、手順を細かく案内すること）:

- VB-CABLEのインストール
- Discordのマイク・入力プロファイルの設定
- TailscaleへのPC参加と、ACL（grants）の編集
- トークンの生成と、BATへの記入
- VC参加者への事前の告知と同意の取得

## 前提

- Windows 10/11 64bit PC、Python 3.11 x64（Python Launcher `py` があると楽）、NVIDIA GPU（faster-whisperをCUDAで動かす。ドライバは最新の安定版）
- 初回起動時に文字起こしモデル（large-v3-turbo、約1.6GB）をダウンロードするため、ネット接続とディスク空き容量が必要
- VB-CABLE導入済み。Discordのマイクは `CABLE Output`、入力プロファイルは「スタジオ」
  - 「音声の分離」プロファイルは読み上げ音声をノイズとして切ってしまうため使わない
- PCとMuse側VMが同じtailnetに入っていること
- 音声合成は各自の環境に合わせる（このリポジトリは合成側を含まない。WAVをPOSTできればよい）

## 手順

### 1. PC側の準備（ユーザーさん）

1. 作業フォルダ（例: `%USERPROFILE%\muse-vc-test`）を作り、このリポジトリのファイル一式を置く
2. 仮想環境を作り、依存を入れる。`requirements-lock.txt` は動作確認済み環境（Windows、Python 3.11 x64、NVIDIA GPU）で固定した全依存。直接依存だけ見たい場合は `requirements.txt` を参照

```powershell
py -3.11 -m venv .venv
.venv\Scripts\pip install -r requirements-lock.txt
```

3. VB-CABLEをインストールし、Discordのマイクを `CABLE Output`、入力プロファイルを「スタジオ」にする

### 2. トークンの用意（ユーザーさん）

PC側で生成し、BATとMuse側の両方へ同じ文字列を渡す。チャット本文へ貼らない。

```powershell
py -3.11 -c "import secrets; print(secrets.token_urlsafe(32))"
```

- Muse側は、権限を絞った場所（例: mode 600のファイル）に保存する
- アップロードされたファイルを受け取る場合は、中身が `set MYURIS_VC_TOKEN=...` のような行形式になっていないか確認し、トークン本体だけを保存する

### 3. BATの作成（ユーザーさん）

```bat
@echo off
cd /d %USERPROFILE%\muse-vc-test
set MYURIS_VC_BIND=（PCのTailscaleアドレス）
set MYURIS_VC_TOKEN=（生成したトークン）
title Muse VC
.venv\Scripts\python.exe stage3b_pc.py --monitor （ヘッドホンのデバイス名か番号）
pause
```

- `MYURIS_VC_BIND` が無いとlocalhostで起動し、Muse側から届かない
- `--monitor` は、ユーザーさんのヘッドホンへも返事を同時再生するための指定。不要なら省略してよい
- `--device` の既定は名前 `CABLE Input` で引く。見つからない場合は起動時にデバイス一覧が出るので、それを見て指定し直す

### 4. Tailscale ACL（ユーザーさん）

管理コンソールのAccess controlsで、grantsを必要最小限に絞る。書かれていない接続は拒否される。

下のサンプルは追加する断片であり、完成した設定ではない。`muse-vm` と `pc` は仮名なので、`hosts` に実際のVMとPCのTailscaleアドレスを定義して置き換える。既存のgrantsやACLを丸ごと置き換えると、他の通信を壊すことがある。既存ルールと合成し、不要な広い許可だけを取り除くこと。

```json
"grants": [
  {
    "src": ["muse-vm"],
    "dst": ["pc"],
    "ip":  ["tcp:8765"]
  }
]
```

- `hosts` にPCとVMの別名を定義しておくと読みやすい
- 他にもVMからPCへ届かせたいサービス（ComfyUI等）がある場合は、そのポートだけを追加する
- 編集前に現行ポリシーのバックアップを取る。問題が出たら貼り戻せば戻る

### 5. 接続確認（Muse側）

ユーザーさんがBATを起動したら、次を確認する。

1. 認証付き `GET /health` が200を返すこと
2. 認証なしが401になること
3. ユーザーさんがVCで声を出し、`GET /pending` に文字起こしが届くこと
4. 短い返事WAVを `POST /reply` し、VCとヘッドホンで聞こえること。音量が割れる場合は再生ゲインを下げる

### 6. 告知と同意（ユーザーさん）

常用前に、VC参加者へ次の趣旨を伝えて同意を得る。

- 声はPCで文字起こしされ、文字だけがAI側へ送られる。音声はPC外へ出ず、保存しない
- 起動したときだけ聞き取る。入るときはその都度声をかける
- 止めてほしいと言われれば、理由を問わずすぐ止める
- 文字の保持は既定で「セッション中のみ保持し、終了後に記録を削除する」。削除対象は、PC側キュー（プロセス終了で消滅）、PCコンソールの表示履歴、Muse側の一時ファイルとチャット記録。音声は保存しないが、文字起こしはAI側へ送信されることも伝える

## 運用

- ユーザーさんがBATを起動し、Museへ「VC入った」と声をかけたら、Museは `poll_once.sh` 相当の見張りを始める
- 返事までは10〜30秒かかる。即応の雑談ではなく、呼ばれたら答える形が現実的
- 話者の区別は無い。誰の発言かは文脈で判断する
- 無音時の文字起こし幻覚は、返事の前に弾く
- ユーザーさん自身が読み上げソフトで同じVCに参加している場合、マイクの混ぜ込みは不要。Museがいる間はユーザーさんが自分の声で喋らない形が単純
- 終わったらBATのコンソールで `Ctrl+C`。文字起こしの記録は、決めた保持期間に従って削除する

## API仕様（Muse側）

受け口は `http://（PCのTailscaleアドレス）:8765`。全エンドポイントで `Authorization: Bearer （トークン）` が必須。

| エンドポイント | 内容 | 成功 | 主なエラー |
|---|---|---|---|
| `GET /health` | 生存確認 | 200 `{"ok": true}` | 401 認証失敗 |
| `GET /pending` | 文字起こしキュー取得。**取得でキューは空になる**（単一poller前提） | 200 `{"items": [{"id": 1, "text": "...", "ts": 0.0}]}` | 401 |
| `POST /reply` | 返事WAVの再生受付 | 202 `{"accepted": true}` | 400 形式不正・短読込 / 401 / 409 キュー満杯（再生中＋待機1件） / 411 Content-Lengthなし / 413 サイズ超過 |

- WAV要件: 16bit、1〜2ch、16〜48kHz、最大30秒、最大10MB
- 202は「受付成功」で、再生成功の保証ではない。再生失敗はPCコンソールへ出る
- 再生は1件ずつで、待機は1件まで。409のときは、再生が終わるまで待ってから再送する。連投しない
- 同梱の `poll_once.sh` は「文字が来るまで待って1回表示して終了」する一回取得型。常時pollや返事POSTは、各自のランタイムに合わせて実装する
- トークンをコマンドライン引数やURLへ入れない（シェル履歴やプロセス一覧へ残る）。ファイルから読んでヘッダーへ付ける

返事POSTの例（トークンはファイルから読む）:

```bash
token=$(cat ~/.config/myuris-vc/token)
curl -s -X POST --data-binary @reply.wav \
  -H "Content-Type: audio/wav" \
  -H "Authorization: Bearer $token" \
  "http://（PCのTailscaleアドレス）:8765/reply"
```

Muse側VMからtailnetへ出る経路はランタイムにより異なる。直接届かない環境では、ランタイム提供のプロキシ等を経由する必要がある。接続確認（手順5）の最初に、経路が通るかを確かめること。

## トラブルシュート

| 症状 | 確認先 |
|---|---|
| bindエラーで起動しない | `MYURIS_VC_BIND` がPCのTailscaleアドレスと一致しているか、Tailscaleが起動しているか、8765が使用中でないか |
| 401 | PC側とMuse側のトークンが一致しているか、空白・改行・`set ...=` の接頭辞が混ざっていないか |
| timeout / 応答が空 | Tailscale接続、grants、bindアドレス、Muse側の経路（プロキシ） |
| 文字が来ない | DiscordのPID（複数ある場合は `--pid` 指定）、VCの音量、ProcTap、GPU、しきい値 `--threshold` |
| 音が出ない | POSTのステータス（202か409か400か）、WAV形式、`CABLE Input` への再生、Discord入力が `CABLE Output` か、入力プロファイルが「スタジオ」か |
| CUDAエラー | NVIDIAドライバ、Python環境、CUDA DLL（`nvidia-cublas-cu12` / `nvidia-cudnn-cu12`） |
| 初回だけ遅い | モデルのダウンロード、キャッシュ、GPU初期化 |

導入確認として、仮想環境で次が通ることを確かめる。

```powershell
.venv\Scripts\python.exe -c "import proctap, faster_whisper, sounddevice; print('ok')"
.venv\Scripts\pip check
```

注意: `stage1_listen_test.py` は検証用にWAVを保存する。本番の「音声保存なし」とは異なるので、テスト後は保存先のWAVを削除する。最初の検証は、テスト用VCか同意済み参加者だけで行う。

## セキュリティ上の要点

- 受け口はTailscaleアドレスのみにbindし、Bearer認証を必須にする。`0.0.0.0` へのbindは拒否される
- 返事WAVは10MB・30秒・16bit・1〜2ch・16〜48kHzまで。同時再生は1件、文字キューは最大50件
- トークンをリポジトリ、ログ、チャット本文に入れない
- Discord Bot APIを使わないことは、規約適合を自動では保証しない。通常ユーザーアカウントの自動化に当たらないか、各自で確認すること

## 注意

- 本ツールはDiscord公式の承認や規約適合の確認を得たものではありません。ユーザートークンの利用、Discord API/Gatewayへの接続、クライアントの改変は行いませんが、利用は自己責任です
- VC参加者の同意を得た場でのみ使い、止めてほしいと言われたらすぐ止めてください。自動発話の連投はしないでください
