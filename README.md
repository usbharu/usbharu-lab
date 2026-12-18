# usbharu-lab

Komodo 2.3.4で管理するサーバーの構成。`komodo`ブランチを同期元とし、GitHubへのpush後に設定とComposeを反映する。

日常の変更は「変更を反映する」、認証情報の更新は「機密情報の置き場所」を参照する。操作には、このリポジトリへのpush権限とKomodoの管理権限が必要。

## 変更を反映する

1. `komodo/resources.toml`、`stacks/ocms/compose.yaml`、`stacks/management/`、`stacks/observability/`を編集する。
2. `python3 scripts/check-config.py`と差分を確認して`komodo`ブランチにコミット・pushする。
3. [Komodo](https://komodo.usbharu.dev)のProcedure `usbharu-lab-gitops`で実行結果を確認する。

ProcedureはResource Sync `usbharu-lab`でリソース定義を同期する。Syncの段階ではデプロイせず、続いて監視、OCMS、管理用スタックの順に`DeployStackIfChanged`を実行する。監視ネットワークを先に作成するため、この順序を維持する。GitHub Webhookは`komodo`ブランチのpushに反応する。5分ごとのスケジュールも同じProcedureを実行するため、Webhookの取りこぼしからも復帰できる。

Gitを設定の基準にするため、KomodoのUIで行った構成変更は次の同期で戻る。Secretの更新はUIで行う。Resource Syncの`managed`（UIからGitへ書き戻す機能）、リソースの自動削除、変数・ユーザーグループの同期は無効。

## 管理する構成

| 場所 | 内容 |
| --- | --- |
| `bootstrap/sync.toml` | 初回に手動設定するResource Sync。実行中のSync自身は同期対象にしない |
| `komodo/resources.toml` | 3つのStack、GitOps用Procedure |
| `stacks/observability/` | Alloy、Ubuntu・Docker・Komodo・OCMSのメトリクス・ログ・トレースをPVE LGTMへ送信、Ubuntu・Docker・Komodo・OCMSのダッシュボード。詳細は[監視の手順](stacks/observability/README.md) |
| `stacks/management/compose.yaml` | Komodo Core・Periphery、MongoDB、Pocket ID、Traefik |
| `stacks/management/traefik/routes.yaml` | OCMS・Pocket ID・KomodoへのHTTPルーティング |
| `stacks/ocms/compose.yaml` | OCMSの7サービス（推薦エンジンを含む）と起動前のマイグレーション。pve3の共有PostgreSQL VM `db-pve3` とCloudflare R2を使用。PVE VM110のremote worker向けに内部APIを `192.168.1.254` へ公開 |
| `ocms-worker/` | PVE VM110上のOCMS remote worker/runtime。pve3のOCMSと同じジョブキューを共有し、LAN経由でPostgreSQLと内部APIへ接続する。Komodo管理外 |

`pve-lgtm/`はKomodo管理外で、PVEホスト上のローカルLGTMスタックのダッシュボード、アラート設定、設定例を保存する。Resource Sync・Procedure・`stacks/`のデプロイ対象には含まれない。`ocms-ubuntu`とpve2の間はWireGuardで接続し、Alloyのメトリクス・ログ・トレースをこのLGTMへ送る。Grafanaのアラートは`pve-lgtm/provisioning/alerting/`のYAMLを唯一の管理元とし、`scripts/apply-grafana-alerting.sh`で手動反映する（自動同期しない）。通知先はDiscord Webhookで、URLはLXC 200の`/opt/lgtm/.env`に置く。取り込み canary、Grafana 設定の差分検知、Komodo GitOps heartbeat、R2 未完了 upload、PostgreSQL / バックアップ、ZFS scrub、oCIS コンテナ状態、外部 dead-man switch は`pve-lgtm/canary/`と`scripts/install-*.sh`で管理する。詳細は[PVE LGTMの手順](pve-lgtm/README.md)と[アラート設定](pve-lgtm/ALERTING.md)を参照する。

`ocms-worker/`はKomodo管理外で、PVE VM110上のOCMS worker/runtimeを管理する。pve3のOCMSと同じPostgreSQLジョブキューを共有し、LANの`192.168.1.253:5434`（DB）と`192.168.1.254:1808x`（内部API）へ接続する。ジョブは`FOR UPDATE SKIP LOCKED`で自動分散する。詳細は[OCMS remote workerの手順](ocms-worker/README.md)を参照する。

`pve3/`はpve3ホスト（HP ProLiant DL360 Gen9）の構成をまとめる。HDD 5台のZFS RAIDZ2プールを`hdd-vm`・`hdd-backup`としてPVEに追加している。Komodo管理下のVM 121 `db-pve3`（共有PostgreSQL）とVM 122 `ocms-pve3`（OCMS）は`hdd-vm`上で動く。詳細は[pve3の手順](pve3/README.md)を参照する。DCSサーバーは[pve-dcsの手順](pve-dcs/README.md)を参照する。

OCMSはServer `ocms-pve3`、PostgreSQLはServer `db-pve3` 上で動く。`ocms-ubuntu` はKomodo・Pocket ID・Traefik・Cloudflare Tunnelと旧DBのバックアップを担当する。Composeのプロジェクト名`ocms`・`ocms-management`はデータ用ボリュームの名前に関わるため、移行なしで変更しない。

OCMSはGitHub Actionsが公開する`ghcr.io/usbharu/ocms:v0.13.2`と`ghcr.io/usbharu/ocms-runtime:v0.13.2-cpu`を指定する。Release公開とpublish成功を確認してからComposeのタグを更新し、pushする。タグの変更でKomodoがpull・デプロイする。ソースのビルドは行わない。モデルはRuntimeの初回推論時に取得する。

外部アップロードAPI（ブラウザ拡張機能など向けのBearer認証）を使う場合は、`/etc/komodo/stacks/management/ocms.env`に`OIDC_API_AUDIENCE=https://ocms.usbharu.dev/api`を設定する。Pocket IDでは同じResource URIのAPIと`uploads:write`権限を作成し、Public Clientをユーザー代理利用で許可する。ブラウザ拡張機能から利用する場合は、その拡張機能IDのoriginを`CORS_ALLOWED_ORIGINS`へ設定する。未設定の場合Bearer認証は無効のままで、従来のCookieセッション認証だけを提供する。

RuntimeはONNXに統一したGHCR CPU版を使用する。旧`OCMS_RUNTIME_IMAGE=ocms-runtime:local`による置き換えは廃止した。既存の`ocms_models`ボリュームは保持し、新しいモデルのキャッシュにも使う。CL Tagger v2の読み込みに合わせてRuntimeのメモリ上限は4 GiB、OCMS VMは8 GiBとし、Catalog/Search/Recommenderは512 MiBとする。推論の初回取得と処理には時間がかかる場合がある。

## Workerの並列処理

v0.6.0では`MEDIA_WORKER_CONCURRENCY=3`を指定し、1つのWorkerプロセスで最大3件のJobを同時に処理する。コンテナの台数は増やさない。PDF内のページ処理は`MEDIA_PDF_PAGE_CONCURRENCY=2`とする。WorkerのCPU上限は2、メモリ1536 MiB・swap込み3072 MiB、平文一時領域のtmpfsは1536 MiBに設定する。

CPU版Runtimeは`WEB_CONCURRENCY=1`・`INFERENCE_THREADS=2`を指定する。推論プロセスごとのモデル重複を避けるため、推論の並列数は増やさない。Jobの並列化によりOCRや変換は同時に進むが、推論は直列になる。約3.8 GiBの試験環境における実メディアの最大負荷・速度は未評価で、並列数3による速度向上は保証しない。

v0.5.0からv0.6.0への更新に追加のDBマイグレーションはない。既存のモデル用ボリューム、DB、暗号鍵、R2のデータを継続利用する。

## おすすめ用サービス

v0.4.0の個人向け「おすすめ」には、Searchに加えて専用の`recommender`が必要。Runtimeと同じCPU版イメージを使い、`uvicorn recommendation_server:app`で起動する。Searchの`RECOMMENDATION_URL`は`http://recommender:8080`とし、推薦サービスがhealthyになってからSearchを起動する。リリースタグだけの更新では、新しく追加されたサービスや接続設定は反映されない。

推薦エンジンはお気に入りのタグ・キャラクターをTF-IDFで評価する。Embeddingのモデル取得や`SEMANTIC_SEARCH_ENABLED`には依存しない。DB・S3資格情報とモデル用ボリュームは渡さず、内部認証と任意のOTLP接続先だけを使用する。1スレッド、CPU上限0.5、メモリ256 MiB・swap込み512 MiBで動作させる。

2026-10-25、デプロイ構成に専用サービスと接続先がなく、推薦APIが503を返すことを確認して追加した。推薦用マイグレーション010と既存ロールの権限は適用済みだったため、DB変更は不要。Komodoで反映後、実TF-IDFでの生成入力・認証・お気に入り自身と同一Blobの除外、実APIのHTTP 200・推薦結果の取得・同一セッションでの表示順維持を確認した。

## DBマイグレーションを伴う更新

現在のスキーマは `version=16, dirty=false`（v0.13.x）。

`migrate`サービスがアプリと同じタグの`ocms migrate up`を実行し、正常終了してからCatalogを起動する。後続サービスはCatalog経由で待機する。`db-pve3`のPostgreSQL 17は継続使用し、DBや暗号鍵を作り直さない。

管理接続は`ocms-pve3`から`db-pve3:5434`へ`ocms_migrate`ロールでTCP接続する（`sslmode=prefer`）。パスワードは`ocms.env`の`OCMS_MIGRATE_PASSWORD`に置き、この接続は`migrate`だけに渡す。通常サービスは引き続き`ocms_catalog`・`ocms_transfer`・`ocms_search`・`ocms_media`を使う。

更新前にBFF・Worker・Search・Transfer・Catalogを停止し、`db-pve3`の`/usr/lib/postgresql/17/bin/pg_dump -Fc`でOCMS DBをバックアップし、同じディレクトリの`pg_restore`で読み出しを検証する。暗号鍵・環境ファイル・旧Composeも`ocms-pve3`上の権限700のディレクトリへ保存し、ファイルは権限600を維持する。バックアップに機密情報を含むため、Gitへ追加しない。PostgreSQL、Pocket ID、Komodo、Traefik、他アプリは停止しない。

旧方式のDBを初めて引き継ぐときだけ、適用済みSQLをスキーマと照合して`ocms migrate baseline <番号>`を実行する。baselineはSQLを再実行せず履歴を登録する。v0.3.0への更新時は006まで適用済みで、007・008が未適用だったため`baseline 6`を使用した。v0.3.0更新で008まで適用し、v0.4.0では010まで移行済み。baselineを再実行しない。標準SQLが権限を付与する`catalog_app`・`transfer_app`・`search_app`・`media_app`はNOLOGINの互換ロールとして作成し、対応する既存`ocms_*`ロールへ継承させる。既存のログインロールやパスワードは変更しない。

その後`migrate up`で007（お気に入り）と008（レーティング）を適用する。008は既存の完了済みタグJobを処理待ちへ戻すため、更新後に既存画像・動画・PDFのレーティングを順次判定する。タグ・キャラクターの手動編集と既存ファイルは保持する。

移行後は`public.schema_migrations`が`version=8, dirty=false`であること、既存Asset・Blob・Original・Principalの件数と新テーブルの権限を確認してから、Komodoで新しい構成をデプロイする。以後の更新はアプリ停止・バックアップ後に同じ`migrate up`を使い、baselineを再実行しない。失敗時はアプリを停止したまま調査し、dirty状態を推測で解除しない。DB変更はGitのrevertだけでは戻らない。

Cloudflare Tunnelは`ocms-ubuntu`（Komodo・Pocket ID）と`ocms-pve3`（OCMS）に分かれている。`ocms.usbharu.dev`は`ocms-pve3`の`cloudflared-ocms`コンテナから`http://192.168.1.254:8080`へ直接転送する。VPSのTraefikの`ocms`ルートとWireGuard経由の経路はフォールバック用に残している。Tunnel・既存の他アプリは、このリポジトリから変更しない。

2026-10-25の更新では、`/var/backups/ocms/v0.3.0-20261025T073358Z`へDBと設定を保存し、読み出し・移行前後の件数一致・新テーブルの権限を確認した。移行履歴は`version=8, dirty=false`。

## 機密情報の置き場所

秘密値・生成済み環境ファイル・バックアップをGitに追加しない。`.gitignore`は環境ファイルや鍵の誤追加を防ぐ補助であり、コミット前にも差分を確認する。

| 保存場所 | 用途 |
| --- | --- |
| KomodoのSecret変数`OCMS_R2_ACCESS_KEY_ID`・`OCMS_R2_SECRET_ACCESS_KEY` | R2アクセス。TOMLには`[[変数名]]`の参照だけを記載 |
| `/etc/komodo/stacks/management/ocms.env`（`ocms-pve3`） | DB各ロールのパスワード、`OCMS_MIGRATE_PASSWORD`、内部認証、OCMSのOIDC設定 |
| `db-pve3` のPostgreSQLロール | `ocms_catalog`・`ocms_transfer`・`ocms_search`・`ocms_media`・`ocms_migrate`。パスワードは`ocms-pve3`の`ocms.env`と一致させる |
| `/etc/komodo/stacks/management/komodo.env` | Komodoの認証・OIDC・Webhook・DB資格情報 |
| `/etc/komodo/stacks/management/pocket.env` | Pocket IDの暗号鍵と設定 |
| `/etc/komodo/stacks/management/.env` | MongoDB起動時の資格情報 |
| `/etc/komodo/secrets/ocms/crypto.yaml`（`ocms-pve3`） | 保存済みメディアの暗号鍵。Transferにのみマウント |
| `/etc/cloudflared/token` | Cloudflare Tunnelのトークン |

ホスト上の環境ファイルは権限600を維持する。暗号鍵は別途バックアップし、再セットアップ時も元の鍵を引き継ぐ。Komodoがclone先に生成する`.komodo.env`も秘密値を含むため、Gitには追加しない。

## 初回接続・復旧

稼働中の環境では設定済み。Core・Peripheryの初期導入、秘密ファイルの復元、DB・データ用ボリュームの復元は先に行う。

1. Server `ocms-ubuntu`・`ocms-pve3`・`db-pve3`が接続済みで、必要なイメージと秘密ファイルが存在することを確認する。OCMSのDBは`db-pve3`のPostgreSQL 17（ポート5434）を使い、移行元の`ocms-ubuntu`のDBはロールバック用に残す。
2. KomodoのResource Syncを`usbharu-lab`という名前で作成し、Repository=`usbharu/usbharu-lab`、Branch=`komodo`、Resource Path=`komodo`に設定する。Managed、Delete、Variables、User Groupsを無効にする。
3. `bootstrap/sync.toml`も参照して設定を確認する。Pending差分を確認してSyncを実行する。Stack定義とProcedureが作成される。
4. Procedure `usbharu-lab-gitops`を実行する。必要ならGitHubのpush用Webhookを`https://komodo.usbharu.dev/listener/github/procedure/usbharu-lab-gitops/komodo`へ登録する。Content typeはJSON、Secretはサーバーの`KOMODO_WEBHOOK_SECRET`と同じ値を安全な経路で設定する。

自動反映を止める場合は、GitHub側のWebhookを無効にし、Gitの`procedure.config.schedule_enabled`と`webhook_enabled`を`false`へ変更して同期する。緊急時はまずKomodoのUIで同じ設定を無効にしてからGitにも反映する。

障害時はKomodoのProcedure・Sync・StackのUpdatesを確認する。管理画面へ接続できなければSSHで`docker ps`と`systemctl status cloudflared`を確認する。構成を戻す場合は対象コミットを`git revert`してpushする。DB・ボリューム・暗号鍵の状態はGitのrevertでは戻らない。

2026-10-25にはPeriphery内の`docker compose up --wait`が長時間残り、OCMSのDeployStackとGitOpsのSync・Procedureが`Resource is busy`になった。OCMSを正常起動した後、Peripheryコンテナだけを再起動して滞留処理を解消した。続けてGitOps Procedureの全段階と、KomodoからのOCMSのDeployStackが成功することを確認した。さらにCoreの再起動時処理で、中断後も実行中表示だった4件の履歴を整理し、実行中件数0と再実行成功を確認した。Core・MongoDB・DB・稼働アプリのデータは作り直していない。正当なデプロイの実行中にもbusyになるため、復旧前に実行履歴とPeriphery内のプロセスを確認する。

v0.3.0反映後は6サービスがhealthy、migrateが終了コード0。既存4件のタグJob再処理とレーティングの保存、生成画像によるCPU版Taggerの応答、OCMS・Pocket ID・Komodoの公開URLのHTTP 200を確認した。Embedding・Whisperの新ONNXモデルは別途事前転送を進めており、完了後に固定コミットのSHA-256を照合して既存モデル用ボリュームへ配置する。

用語: Resource SyncはTOMLとKomodoのリソースを同期する機能、Procedureは順番に実行する処理、StackはComposeのデプロイ単位。
