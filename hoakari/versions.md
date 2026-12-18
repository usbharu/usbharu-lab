# TOLO staging versions
#
# - 1 行 1 リポジトリ。`- <repo>: <ref>` 形式（`#` 始まりはコメント）
# - ref は full/short commit hash・ブランチ・タグのいずれか
# - ブランチは scripts/build.sh を実行した時点の先頭コミットに解決され、
#   解決後の full sha が状態ディレクトリの versions.resolved.md に記録される
# - 全リポジトリの記載が必須。欠落・不明なリポジトリ名はエラーになる
#
# 初期値は tolo-manifest d29ebbb の base/kustomization.yaml の pin と、
# components/idp が使う tolo-idp のリリースタグ v0.8.0。

- tolo-manifest: d29ebbbee8ffadafba2620c5a81c912dccfa6eac
- tolo-service-gateway: 9650226472470bf4f03daf7f837ed4ae9a40488d
- jetstream-http-push: 6be7d1717da9aa26c5692b07edb60927c5cd61a0
- tolo-tenant-management: c2ad0728e8dc1e1c20e1d4421e1685a16a201ba6
- tolo-graph-authoring: c935e917431847ad595730852d3d8ac3165baef5
- tolo-observation: 48ae4ed39b66a0c2243f4316b7656fcf546d8d65
- tolo-operation: 6e6772ddd241d25d6d96ba9cde840bdde5219bb4
- tolo-flow-control: 5777ba576bd04a232eab1c26b64cf82e5a417809
- tolo-edge-bridge: b0d336a0d81c042db1c809e09913199261c2f982
- tolo-guest: 01dd3a0817ab2c7f3878f1a3ba2fc81e85f015dc
- tolo-realtime: 0ae71f5dc654bc7a7dc01e1d9127a71ed153a5ae
# tolo-web: tolo-manifest / tolo compose の git context に書かれた full sha は誤りだったため、
# v0.19.0 タグの実際の commit (4673f2aab7a3e2237c3c99baf84abb305c7ea29b) に修正
- tolo-web: 4673f2aab7a3e2237c3c99baf84abb305c7ea29b
- tolo-idp: v0.8.0
