# TOLO staging on vm-123

`tolo-manifest`（Kubernetes 版の本番相当構成: `base` + `components/idp`）を Docker Compose に写した
staging 環境を vm-123 で動かすためのデプロイキットです。

- fake IdP / Firebase エミュレータ / モック認証は使いません
- tolo-idp は production プロファイル + 永続 RSA 鍵 + seed ユーザーで起動します
- サービスイメージは `versions.md` に書いたコミットのツリーと Dockerfile から、その場で本番ターゲットをビルドします
- 自動同期はしません。`versions.md` を編集して `scripts/deploy.sh` を実行したときだけビルド・反映します

## 公開構成

```
ブラウザ
  │ HTTPS (Let's Encrypt: tolo.usbharu.dev, *.tolo.usbharu.dev)
  ▼
ocms-ubuntu の既存 nginx — TLS 終端・Host を保ったまま既存 wg0 へ転送
  │ WireGuard (ocms-ubuntu <vps-wg-ip> → vm-123 <vm-wg-ip>:80)
  ▼
vm-123 ingress (Caddy, ${TOLO_WG_IP}:80)
  ├─ auth.tolo.usbharu.dev            → tolo-idp:8080
  ├─ api.tolo.usbharu.dev             → service-gateway:8080
  ├─ signaling.tolo.usbharu.dev       → edge-bridge:8787
  └─ tolo.usbharu.dev, その他の *.tolo.usbharu.dev → web:3000
```

| 用途 | URL |
| --- | --- |
| web root | https://tolo.usbharu.dev |
| テナント（seed） | https://test.tolo.usbharu.dev |
| IdP issuer | https://auth.tolo.usbharu.dev |
| Gateway API | https://api.tolo.usbharu.dev |
| Edge Bridge (ESP カメラ / 装置初期設定用) | https://signaling.tolo.usbharu.dev |

Cloudflare の DNS レコードは **DNS only（グレー雲）** にしてください。
オレンジ雲にすると 2 段サブドメインの Edge 証明書が必要になり有料になります。

## ファイル構成

```
hoakari/
  versions.md              デプロイするリポジトリ × コミット/ブランチの箇条書き（唯一の正本）
  compose.staging.yml      本番相当の Compose 定義
  config/ingress/Caddyfile vm-123 側の内部 ingress（Host ルーティング）
  scripts/
    lib.sh                 共通設定・バージョン解決・ビルド対象の対応表
    bootstrap.sh           vm-123 の初回セットアップ（Docker, swap, 秘密鍵生成など）
    build.sh               versions.md を解決し、未ビルドのイメージだけ作る
    deploy.sh              build → compose up → readiness → seed
    setup-wireguard-vm.sh  vm-123 の生 WireGuard 設定
    apply-dashboard.sh     TOLO ダッシュボードを PVE LGTM の Grafana に反映
    install-bot.sh         vm-123 に Discord bot の venv / systemd unit を導入
  bot/
    bot.py                 Discord bot（/status /versions /deploy /rollback /logs）
    requirements.txt       discord.py
  config/alloy/config.alloy  vm-123 のメトリクス・ログ・トレース収集設定
  dashboards/tolo-staging.json  Grafana ダッシュボード（uid: tolo-staging）
  vps/
    setup-ocms-ubuntu.sh   ocms-ubuntu の既存 nginx/wg0 に TOLO 用 peer・DNS・証明書・vhost を追加
    nginx/tolo.conf        ocms-ubuntu nginx の TLS 終端 + vm-123 ingress への転送（__TOLO_WG_IP__ を置換）
  wireguard/
    wg0-vm.conf.example, wg0-vps.conf.example
```

VM 上のデータ:

| パス | 内容 |
| --- | --- |
| `/opt/hoakari/kit` | このディレクトリの配置先（例） |
| `/opt/hoakari/repos/<repo>.git` | 各リポジトリの bare mirror |
| `/opt/hoakari/state/tolo-manifest/<sha>/` | マウントする config / seed スクリプトの展開先 |
| `/opt/hoakari/state/resolved.env` | 解決済みイメージタグ・マニフェストパス |
| `/opt/hoakari/state/versions.resolved.md` | 解決済み full sha の記録 |
| `/opt/hoakari/state/deploy.env` | compose に渡す生成済み env（secrets を含む mode 600） |
| `/etc/hoakari/staging/secrets.env` | DB パスワード・client secret など（初回生成） |
| `/etc/hoakari/staging/settings.env` | ドメイン・WireGuard IP・Firebase 設定 |
| `/etc/hoakari/staging/signing-key.pem` | service-gateway 内部 JWT 署名鍵 (P-256) |
| `/etc/hoakari/staging/jwk-private-key.pem` | tolo-idp 署名鍵 (RSA 2048) |
| `/etc/hoakari/staging/seed-users.json` | tolo-idp seed ユーザー（ログインパスワード含む） |
| `/etc/hoakari/staging/introspection-client-secret` | gateway-introspection の secret |
| `/etc/hoakari/staging/npm-token` | tolo-web ビルド用 GitHub Packages read token（要用意） |
| `/etc/hoakari/staging/firebase-credentials.json` | 実 Firebase のサービスアカウント JSON（要用意） |
| `/etc/hoakari/staging/models/` | tolo-web の `/app/public/models` にマウント（要用意） |

## 必要な手動準備

### 1. ocms-ubuntu の TOLO ingress

VPS は `ocms-ubuntu`。既存の nginx（80/443）、WireGuard `wg0`、
certbot（Cloudflare DNS プラグイン導入済み）をそのまま使い、TOLO 用の設定だけを追加します。
実際の IP はホスト上でのみ管理し、Git には置きません。

```bash
# ocms-ubuntu 上（キットのディレクトリで）
sudo CLOUDFLARE_API_TOKEN='<Zone:DNS:Edit 権限の API トークン>' \
  CERTBOT_EMAIL='you@example.com' \
  VPS_IP='<ocms-ubuntu-public-ip>' \
  TOLO_WG_IP='<vm-wg-ip>' \
  VM_WG_PUBLIC_KEY='<vm-123 の wg 公開鍵>' \
  bash vps/setup-ocms-ubuntu.sh
```

- `wg0.conf` をバックアップして peer `<vm-wg-ip>/32` を追記し、`wg set` で即時反映（既存 peer には触れない）
- Cloudflare DNS に `tolo.usbharu.dev` と `*.tolo.usbharu.dev` の A レコード（`<ocms-ubuntu-public-ip>`、**DNS only / proxied=false**）を作成・更新
- certbot で `tolo.usbharu.dev` と `*.tolo.usbharu.dev` の証明書を Cloudflare DNS-01 で取得
- `/etc/nginx/conf.d/tolo.conf` を設置し、`nginx -t` → reload。更新時の reload フックも追加

ocms-ubuntu の既存 UFW は TCP 80/443 と UDP 51820 を許可済みなので変更不要です。

この環境では `cf` CLI を使って設定済みです:

- A レコード: `cf dns records create --zone usbharu.dev --body '{"type":"A","name":"tolo.usbharu.dev","content":"<ocms-ubuntu-public-ip>","ttl":1,"proxied":false}'`（`*.tolo.usbharu.dev` も同様）
- certbot 用トークン: `cf user tokens create --name tolo-certbot-dns --policies '<Zone usbharu.dev の DNS Write + Zone Read>'` で作成した値を ocms-ubuntu の `/etc/cloudflare/tolo-credentials.ini` に配置

### 2. vm-123 の WireGuard

vm-123 は ocms-ubuntu の既存 `wg0` に参加済みです（`/etc/wireguard/wg0.conf`）。
実際の IP・鍵は VM 上でのみ管理します。別のマシンからやり直す場合:

```bash
sudo bash /opt/hoakari/kit/scripts/bootstrap.sh
sudo WG_VM_PRIVATE_KEY='<vm-123 の wg 秘密鍵>' \
  WG_VPS_PUBLIC_KEY='<ocms-ubuntu の wg 公開鍵>' \
  WG_VPS_ENDPOINT='<ocms-ubuntu-public-ip>:51820' \
  WG_VM_ADDRESS='<vm-wg-ip>/32' \
  WG_VPS_ADDRESS='<vps-wg-ip>/32' \
  bash /opt/hoakari/kit/scripts/setup-wireguard-vm.sh
```

`bootstrap.sh` は初回にログインパスワードを表示します（`seed-users.json` に保存）。
2 回目以降は既存の秘密鍵・パスワードを上書きしません。

### 4. 実 Firebase / npm token / モデル / 設定

- `/etc/hoakari/staging/settings.env` に以下を設定（ホスト固有値は Git に置かない）
  - `TOLO_WG_IP`: vm-123 の WireGuard IP
  - `TOLO_LGTM_OTLP_ENDPOINT`: PVE LGTM の OTLP/HTTP エンドポイント（例: `http://<lgtm-host>:4318`）
  - `TOLO_FIREBASE_PROJECT_ID` と `TOLO_FIREBASE_API_KEY`（Firebase コンソールのプロジェクト ID と Web API キー）
- 実 Firebase プロジェクトで Firestore と Authentication を有効にし、セキュリティルールを本番同等にする
- 実 Firebase のサービスアカウント JSON（Firestore / Firebase Auth を操作できる権限）を
  `/etc/hoakari/staging/firebase-credentials.json` に置く:

  ```bash
  sudo install -m 0440 -o root -g 65532 /path/to/firebase-service-account.json \
    /etc/hoakari/staging/firebase-credentials.json
  ```

- `read:packages` 権限の GitHub トークンを `/etc/hoakari/staging/npm-token` に置く（mode 600）
- 人検出モデルを `/etc/hoakari/staging/models/` に置く（空でも起動はするが人数検出は動かない）
- tolo-web のビルドには GitHub Packages の認証が必要です

## 使い方

1. `versions.md` の該当行を書き換える（full/short commit hash、ブランチ、タグ）
2. 必要ならイメージだけ先に作る:

   ```bash
   bash /opt/hoakari/kit/scripts/build.sh
   ```

   - 未ビルドのコミットだけ `docker build` する（タグ `ghcr.io/pj-hoakari/<image>:sha-<12桁>`）
   - `tolo-web` は `npm_token` build secret、`*-migrate` は `migrate` ステージ、`tolo-idp` は JVM イメージをビルド
   - そのコミットの Dockerfile に必要なステージがなければ明示エラー
   - tolo-manifest も同じように指定コミットへ解決され、config / seed スクリプトが展開される

3. 反映:

   ```bash
   bash /opt/hoakari/kit/scripts/deploy.sh
   ```

   - 未ビルドイメージをビルド → `docker compose up -d --wait --no-build` → readiness 待ち → seed 実行
   - ビルドが 1 つでも失敗した場合は compose に触らず終了（稼働中スタックは無変更）
   - 解決後の full sha は `/opt/hoakari/state/versions.resolved.md` に残る

4. 切り戻しは `versions.md` を前のハッシュに戻して `deploy.sh` を再実行（イメージは残っているのですぐ戻る）

停止・状態確認:

```bash
cd /opt/hoakari/kit
sudo docker compose --project-name hoakari-staging \
  --env-file /opt/hoakari/state/deploy.env -f compose.staging.yml ps -a
sudo docker compose --project-name hoakari-staging \
  --env-file /opt/hoakari/state/deploy.env -f compose.staging.yml down
```

ログイン:

- https://test.tolo.usbharu.dev を開く
- ユーザー名 `owner`、パスワードは `/etc/hoakari/staging/seed-users.json` の `password`
  （`sudo jq -r '.users[0].password' /etc/hoakari/staging/seed-users.json`）
- seed ユーザーのパスワードを変える場合は `seed-users.json` を書き換えたうえで `tolo-idp-db-data` ボリュームを作り直す
  （tolo-manifest と同じく、DB の内容と seed が食い違うと tolo-idp は起動しない）

## 監視・ダッシュボード

vm-123 の `alloy` コンテナが Ubuntu ホスト、Docker コンテナ（cAdvisor）、TOLO コンテナの
ログを収集し、`settings.env` の `TOLO_LGTM_OTLP_ENDPOINT`（PVE LGTM の OTel Collector）へ
OTLP/HTTP で送ります。`config/alloy/config.alloy` はプレースホルダを持ち、`scripts/deploy.sh` が
`/opt/hoakari/state/alloy.config.alloy` に実値を埋め込んでマウントします。
TOLO の Go サービスと tolo-web は `OTEL_EXPORTER_OTLP_ENDPOINT=http://alloy:4318` で
トレースを Alloy に送ります。

- ラベル: `lab_host=vm-123`, `service.namespace=tolo-staging`
- Mimir: ホスト・コンテナ・Alloy 自身のメトリクス
- Loki: `{service_namespace="tolo-staging"}` の TOLO コンテナログ
- Tempo: `resource.service.namespace = "tolo-staging"` のトレース
- Grafana: https://grafana.usbharu.dev/d/tolo-staging/tolo-staging-c2b7-vm-123
  （`usbharu-lab` フォルダ、uid `tolo-staging`）
- ダッシュボードの管理元: `dashboards/tolo-staging.json`
- 反映: Mac など pve2 に root SSH できる環境で `PVE_HOST=root@<pve2-host> bash scripts/apply-dashboard.sh`
  （LXC 200 の provisioning ディレクトリへコピーし、Grafana を reload して
  config canary の baseline も更新）
- TOLO の監視用のアラートルールはまだ追加していません。必要なら `pve-lgtm/provisioning/alerting/`
  に追加して `scripts/apply-grafana-alerting.sh` で反映する

## Discord bot

vm-123 上で systemd サービス `hoakari-bot` として動きます（`versions.md` を編集して
`scripts/deploy.sh` を実行するのと同じ操作を Discord から行う）。

- `/help` — 使い方とコマンド一覧（ephemeral）
- `/status` — 現在の環境表示（URL、ヘルスチェック、起動コンテナ、last-good のコミット、未反映の変更）
- `/versions` — `versions.md`（希望）と last-good（実際にデプロイ済み）の一覧
- `/deploy repo=ref ...` — `versions.md` を更新してビルド・デプロイ（例: `/deploy tolo-observation=main tolo-web=abc1234`）
- `/deploy-latest` — 全 13 リポジトリの default branch の HEAD を `git ls-remote` で解決し、`versions.md` を一括更新してデプロイ
  - ビルド・起動は非同期で実行され、進捗（リポジトリごとのビルド状態 + コンテナごとの状態: build中/起動中/healthy/失敗/完了）をチャンネルに投稿
  - 失敗時は失敗コンテナのログ末尾とデプロイログ末尾を embed に表示
  - 実行できるのは Administrator / Manage Server 権限を持つユーザー、または `HOAKARI_ADMIN_USER_IDS` のユーザー
- `/rollback` — `last-good.md` の内容に戻して再デプロイ
- `/logs service:<name> lines:<n>` — コンテナログの末尾を表示（ephemeral）

デプロイ成功時に `scripts/deploy.sh` が `/opt/hoakari/state/last-good.{md,env,resolved.md,timestamp}`
を更新し、bot の `/status` はこの last-good を表示します。

初回セットアップ:

1. Discord Developer Portal で Application を作成し、Bot の Token を発行
2. 招待 URL（`scope=bot applications.commands`、権限は Send Messages / Embed Links / Read Message History など）でサーバーに追加
3. vm-123 で `sudo bash /opt/hoakari/kit/scripts/install-bot.sh`
4. `/etc/hoakari/bot.env`（root 0600）に `DISCORD_BOT_TOKEN` を設定
   （必要なら `HOAKARI_ADMIN_USER_IDS` と `HOAKARI_ALLOWED_CHANNEL_IDS` も）
5. `sudo systemctl enable --now hoakari-bot.service`、ログは `journalctl -u hoakari-bot -f`

## 補足

- `tolo-idp` は Dockerfile の JVM ビルドを使います（公式配布の native イメージは CI で 12GiB 必要とされており、この VM では非現実的なため）
- 秘密鍵・パスワード・`firebase-credentials.json`・`npm-token` は `/etc/hoakari/staging/` に集約されます。バックアップ対象です
- ドメインを変える場合は `config/ingress/Caddyfile`、`vps/nginx/tolo.conf`、`vps/setup-ocms-ubuntu.sh` の `DOMAIN`/`server_name`、初回生成後の `settings.env` を合わせて変更してください
