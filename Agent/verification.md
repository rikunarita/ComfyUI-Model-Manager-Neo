# 検証・性能調査

## 1. 今回の検証結果

| 検査                  | 結果                                                                                    |
| --------------------- | --------------------------------------------------------------------------------------- |
| Ruff check            | 成功（`py __init__.py tests scripts conftest.py`）                                      |
| Ruff format --check   | 成功（57 ファイル）                                                                     |
| mypy                  | 成功（16 ソースファイル）                                                               |
| pytest                | 565 成功、7 スキップ（追加の競合テスト後に最終再実行）                                  |
| Prettier --check      | 成功                                                                                    |
| vue-tsc               | 成功                                                                                    |
| ESLint                | 成功                                                                                    |
| Stylelint             | 成功（Node 26）                                                                         |
| dependency-cruiser    | 成功（140 モジュール、427 依存）                                                        |
| fallow dead-code      | エラーなし。Ruff はシステム提供バイナリであることの警告のみ                             |
| fallow dupes          | エラーなし。UI ラッパーに 9 行の重複が 1 グループ                                       |
| Vite production build | 成功。`web/` を再生成                                                                   |
| cargo fmt / check     | この作業環境に Rust ツールチェーンがないため未実行。Actions の `native-test` で確認する |

追加テストでは、置換時の旧モデル・説明・プレビューの扱い、失敗時の復旧、タスク作成後の変更拒否、
ダウンロード中に別タスクが作成したファイルの拒否、永続タスクのラウンドトリップ、
HF / ModelScope README、ハブの 40 桁コミット検証を確認した。別ファイルシステム上の
モデルライブラリへの置換と、新しいプレビューの引き継ぎも検証した。

## 2. 性能向上の余地

結論として、**現時点で根拠なく新しいパッケージを追加すべき領域は見当たらない**。
すでに主要な高速化は採用済みで、残る候補はプロファイル結果が乏しい。

### 2.1 調査済み・採用済み

- JSON: `jiter` を採用済み。`docs/BENCH.md` の同一セッション実測では `simd-json` より約 17.7 倍、
  `serde_json` より約 13.5 倍速い。比較を繰り返すより回帰監視が有効。
- ハッシュ: `sha2` の実行時 CPU 機能検出、`blake3`、マルチハッシュの 1 パス化を採用済み。
  SHA-NI 非搭載機ではハッシュが律速であり、BENCH の実測がその根拠。
- モデル走査: mmap、Rayon 並列処理、永続インデックス、ZipNN のネイティブ圧縮を採用済み。
- フロントエンド: 仮想スクロール、遅延読込、遅延プローブを実装済み。仮想化ライブラリの追加で
  現在の固定行グリッドより明確な改善があるという測定はない。

### 2.2 条件付き候補

- **HTTP 基盤の Axum / reqwest への置換**: `docs/BENCH.md` に aws-lc-sys のビルド問題と
  実測上の不採用記録がある。現状の aiohttp を維持し、ボトルネックが API 境界で測定された場合のみ再検討する。
- **orjson**: 小さな JSON 応答のシリアライズを改善する可能性はあるが、現在の主要処理は
  テンソルヘッダ解析・ハッシュ・I/O であり、全体性能の改善は未測定。追加前に py-spy と
  HTTP 応答時間の分布を取る。
- **SHA-NI の明示ビルド**: `sha2` は実行時検出を使用する。`target-cpu=native` ビルドは配布バイナリの
  移植性を損なうため採用しない。SHA-NI 搭蔵機でのスループットを CI で計測する価値はある。
- **重複 UI ラッパーの整理**: `TooltipContent.vue` と `DropdownMenuContent.vue` の 9 行が重複している。
  性能改善ではなく保守性の改善であり、両者の behavior を十分にテストしてから統合する。

## 3. 環境変数が上書きされる機構

### 3.1 直接の環境変数書き込み

`py/`、`scripts/`、`tests/` を調査した範囲では、`os.environ[...] = ...`、
`os.environ.setdefault(...)`、`os.environ.update(...)`、`os.putenv(...)` による実行時の環境変数変更はない。
テスト内の該当文字列はサブプロセス用スクリプトを生成するものであり、pytest プロセスの環境を変更しない。

### 3.2 上書きに近い実際の機構

- Hugging Face ミラー経由のダウンロードは `download_model_file_http()` を直接使用する。
  ミラーは Xet CAS をプロキシしないため classic HTTP/LFS で取得する設計だが、
  `huggingface_hub.constants` などのプロセス全体設定は**変更しない**。
  公式エンドポイントへ戻すと Xet は即座に再び利用される。
- 認証情報は主に環境変数から読み込み、プロセス内の認証ストアに保持する。UI から設定した値も
  同じストアを経由するため、既存の環境変数由来トークンが UI の更新前後で優先される可能性がある。
  環境変数自体の上書きではなく、認証情報の優先順位として扱う。

### 3.3 外部 SDK

調査時点で導入されている `huggingface_hub` / `modelscope_hub` のソースでは、上記のような
環境変数への直接代入は見つからなかった。SDK が参照する環境変数（HF_HOME、HF_HUB_OFFLINE、
Xet 関連設定など）を ComfyUI 外で設定している場合は、そちらが SDK の動作を左右する。

## 4. GitHub Actions

コミット `954c674` の `dev` push に対して、CI・native・Security の 3 ワークフローが
すべて成功した。native はビルド、5 OS/ABI のテスト、fuzz-smoke、サイズ予算、
統合テスト、ARM64 フリースレッド import を含む。`pgo-measure` は設計どおりスキップ。

## 5. 残る確認事項

- 実ブラウザでのキーボード操作、ダーク／ライト表示、モバイル幅での Liquid Glass 表示。
- プライベートリポジトリでの HF / ModelScope ピン留めコミットの実ダウンロード。
  ローカルテストはネットワークをモックし、認証・転送そのものはモックしない。

## 6. Liquid Glass の目視確認

Chromium で実際のマネージャーとモデル詳細を描画し、ダーク／ライト両方で確認した。
検証用ページには ComfyUI と同じ「非レイヤーの要素別ボタン・入力スタイル」を意図的に
追加し、従来は不透明なグレーになる競合ケースも再現した。修正後はボタン、入力、
タブ、ツリー行、カード、タスク、進捗、ダイアログ、ツールチップが共通の半透明素材、
薄い縁、上部ハイライト、下方の屈折影、一定のぼけで描画されることを確認した。
ホバーはボタン 1 px・カード 2 px の控えめな浮き上がりに統一した。

## 7. 追加精査セッション（main tip `c38acc9` 起点）の実測結果

変更はワークフロー 2 本・`Agent/MEMO.md` §8・テスト 4 モジュール（新規 1 + 強化 3）。
Rust コア、`native/bin/` の出荷バイナリ 10 本、`web/` バンドル、`src/` 前端ソースは無変更。

| 検査                                           | 結果（実測）                                                                                                                                                                                                                        |
| ---------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 変更ファイル（本次）                           | `.github/workflows/{native,web-bundle}.yml`・`.github/zizmor.yml`・`native/Cargo.lock`・`native/bin/README.md`・`tests/`×5（新規 1）・`Agent/MEMO.md`・`Agent/verification.md`                                                      |
| pytest（成果物あり）                           | **594 passed / 0 failed**（`dev` tip 実測。変更前は 578）                                                                                                                                                                           |
| pytest（成果物なしモード）                     | **427 passed / 151 skipped**（`native/bin` を退けた別 worktree で実行、git 履歴から復元済み）                                                                                                                                       |
| 対象モジュールの単独実行                       | loader 27 / recipe 29 / script 44 / verifier 146 / size-budget 10 / publish 11 / staging 10 / contract 29 / distribution 36 / web-bundle 14 = **全緑**（収集順依存なし）                                                            |
| Ruff check / format                            | 0.17.5（CI ピン）で 0 件・58 ファイル済み整形                                                                                                                                                                                       |
| mypy                                           | 2.4.1、16 ソースファイル 0 件                                                                                                                                                                                                       |
| Prettier（全ツリー）                           | 3.10.1、unchanged                                                                                                                                                                                                                   |
| vue-tsc / ESLint / Stylelint                   | Node 26.10.0・pnpm 12.8.1（CI と同一）で 0 件（Stylelint は Node 26 が必須: Node 20 では postcss-selector-parser 側で落ちる）                                                                                                       |
| dependency-cruiser                             | 0 件（140 モジュール / 427 依存）                                                                                                                                                                                                   |
| Fallow dead / dupes                            | exit 0（既存の note・clone group 1 件のみ）                                                                                                                                                                                         |
| Vite production build                          | 差分は `web/version.yaml` の `build_time` のみ → 規程どおり復元（同コミットへ同梱しない）                                                                                                                                           |
| `pnpm exec vite build` 後の render-bench       | `--cross-check` 実走で `gates.rustJsTreeIdentical: true`・`gates.passed: PASS`                                                                                                                                                      |
| 断言 heredoc の実データ照合                    | native.yml から YAML パースで抽出 → 実レポートで **exit 0** / skip(null)・不一致(false)・レポート欠落は **すべて非 0** を実測                                                                                                       |
| `bash -n` / ShellCheck                         | 全ワークフロー 90 run ステップ構文 OK（native 65 / web-bundle 4 / ci 15 / fuzz-long 3 / branch 1 / cache 2）。`scripts/build-native.sh` は 0.10.0 で指摘 0                                                                          |
| zizmor                                         | **1.31.1（CI ピン）** `--offline` → **No findings（16 ignored / 50 suppressed）**（baseline と同数）                                                                                                                                |
| actionlint                                     | 1.7.7、既知の `windows-11-vs2026-arm` runner-label 未収録 5 件のみ（新規指摘なし）                                                                                                                                                  |
| Rust ゲート                                    | 本次は無変更のため対象なし（`native-test` ジョブが CI で実行）                                                                                                                                                                      |
| `native/bin` 完全性                            | 10 バイナリを `git hash-object` で main の blob と照合 → **全件一致**                                                                                                                                                               |
| osv-scanner 2.7.1（CI と同一版・ローカル取得） | 更新前 `native/Cargo.lock` = **exit 1**（RUSTSEC-2026-0649/0650）、serde_json 1.0.157 化後は **exit 0 / No issues found**。CI と同じ 4 lockfile・config 自動発見の呼び出しでも exit 0 を実測                                        |
| cargo check / test / fmt / clippy（znn-codec） | stable 1.100.1 で全緑・指摘 0（lock の serde_json 1.0.154→1.0.157 の 1 パッケージ更新に伴う検証）                                                                                                                                   |
| 変異プローブ（本次）                           | 実装・ワークフロー 88 件を適用。**生存 8 件のうち 5 件は等価変異または到達不能な防御的冗長**、3 件の実穴（size-budget の `cafebabf` 未実行・web-bundle の無検証・shell 旗の結線不良）は本次の修正／新規テストで **CAUGHT を再実測** |

## 8. 過去作業の再検証セッション（2026-12-08、dev tip `8d7aba6`）の実測結果

依頼文が参照する旧計画書の段階（safetensors パイプライン／デルタ圧縮 + バッチプリミティブ）は
2026-09-24/25 に実装完了済み（git 履歴の旧計画書・BENCH §7/§8）。本次は再実装ではなく
**完了チェックリスト照合 + 全ゲート再実行**を実施した（MEMO §9）。変更は README×4 の節移動
（MEMO §9.3）と `Agent/MEMO.md` §9 / 本節のみ。Rust ソース・`native/bin/` の出荷バイナリ 10 本・
`web/` バンドル・`src/` 前端ソース・ワークフローは無変更。

実行環境: Debian 13 / 8 vCPU / 22 GiB RAM（本次セッションのサンドボックス。旧環境レポートの
1 GiB 機とは別物）。Python 3.12.13 / Node 26.10.0 / pnpm 12.8.1 / Rust stable 1.100.1
（いずれも CI ピンと同一版）。

| 検査                                                  | 結果（実測）                                                                                                                                                                                                                                                                                     |
| ----------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| pytest（プリビルト成果物あり）                        | **594 passed / 0 failed**（32.6 s。§7 の dev tip 実測と同数）                                                                                                                                                                                                                                    |
| Ruff check / format                                   | 0.17.5（CI ピン）で 0 件 / 58 ファイル済み整形                                                                                                                                                                                                                                                   |
| mypy                                                  | 2.4.1、16 ソースファイル 0 件                                                                                                                                                                                                                                                                    |
| cargo fmt --check / check / clippy                    | stable 1.100.1 で全緑。clippy は `--workspace --all-targets --all-features -- -D warnings`（CI の native-test と同一呼び出し）で指摘 0                                                                                                                                                           |
| cargo test -p znn-codec                               | **210 passed / 0 failed**（unit 206 + extended_band 4）。プールキャッシュ回帰 `explicit_thread_counts_reuse_cached_pools`、SEGFAULT クラス `segfault_class_totals_roundtrip`、verify=false の honest-skip 回帰を含む                                                                             |
| cargo test -p mm-core --no-default-features           | 5 passed / 0 failed（libpython リンク経路）                                                                                                                                                                                                                                                      |
| cargo build --release -p mm-core                      | 36 s（6 jobs）。**4,130,096 B ≤ 5 MiB**（78.8 %）                                                                                                                                                                                                                                                |
| 新ビルドのハンドシェーク                              | `api_version()=6` / `core_version()=0.4.0+8d7aba6c6` / delta・walk/move・tensor tree・watcher・webp API の存在を確認                                                                                                                                                                             |
| 公式相互運用ゲート（pip zipnn 0.5.4 実 against）      | **L5 GATE: PASS** — A/B/C + デルタ D（Neo streaming → 公式 / 公式 single・streaming → Neo）+ E0–E4。プリビルト `mm_core 0.4.0+def30c127` against                                                                                                                                                 |
| render-bench `--cross-check`（CI 相当縮小パラメータ） | **gates: PASS** / `rustJsTreeIdentical: true` / keystroke p95 0.87 ms ≤ 16 ms / tree rows parity（collapsed + expanded 950 行）true                                                                                                                                                              |
| vue-tsc / ESLint / Stylelint / Prettier               | Node 26.10.0・pnpm 12.8.1（CI と同一）で 0 件                                                                                                                                                                                                                                                    |
| dependency-cruiser                                    | 0 件（140 モジュール / 427 依存）                                                                                                                                                                                                                                                                |
| fallow dead / dupes                                   | exit 0（既知の note のみ: ruff はシステム提供バイナリ警告 / 9 行 UI ラッパー clone 1 グループ）                                                                                                                                                                                                  |
| Vite production build                                 | 成功。差分は `web/version.yaml` の `build_time` のみ → 規程どおり復元（同コミットへ同梱しない）                                                                                                                                                                                                  |
| README 節移動の機械照合                               | 4 言語とも「削除行 == 追加行（details/summary ラッパーと空行を除く）」が diff で完全一致。Prettier 緑                                                                                                                                                                                            |
| GitHub API（過去証跡の再確認）                        | fuzz-long **run 2 `36114455354` = 4/5 緑・blob_decompress OOM 失敗**（used 4097 MB / limit 4096 MB、11:40:19Z。run 完了 11:44:31Z ≈ 11:45 UTC）。**run 3 `36148521214` = 全 5 ターゲット 3h SUCCESS**（14:35→17:36Z）+ l2-full 緑。#4〜#20 すべて success（最新 #20 = 2026-12-06、7 ターゲット） |
| GitHub API（現行証跡）                                | dev tip `8d7aba6`: CI #590 / native #506（26 job・publish-bin と pgo-measure は設計どおり skip）/ Security #280 すべて success。Security #279 の osv 失敗は serde_json 1.0.157 化（`8d7aba6`）で解消済み                                                                                         |
| リポジトリ設定                                        | `delete_branch_on_merge=true` なお有効（API 実測。ユーザー専任の決定事項として変更しない — MEMO §8.7/§9.4）                                                                                                                                                                                      |

## 9. 並行セッション統合と追加修正（2026-12-08 夜・`ab101ba` 起点）の実測結果

§8 の再検証セッションと並行して走っていたセッションの統合記録（MEMO §10）。
`ab101ba` 上へ独自修正のみを再適用: README×4 の zh 個数・句読点訂正と
モジュール数 16 → 18 同期（`a1685a8`）、§8 履歴記録の旧段階名正規化（`df7b23b`・
§9.4 の処方準拠）、MEMO §10 / 本節。コード・ワークフロー・`native/bin/`・`web/` は無変更。

| 検査                                           | 結果（実測）                                                                                                                                                                                                                                                   |
| ---------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| ローカル全ゲート独立再実行                     | pytest **594 passed** / ruff 0.17.5 / mypy 16 files / vue-tsc・ESLint・Stylelint・Prettier（Node 26.10.0 + pnpm 12.8.1）/ depcruise 0 violations / fallow exit 0 / cargo fmt・check・clippy `-D warnings` 0 件・znn-codec 206+4 緑（rustc 1.100.1）= §8 と一致 |
| vite build / render-bench                      | 差分 `build_time` のみ（復元）/ `--cross-check` **gates PASS**（`rustJsTreeIdentical: true`・証跡 /tmp 出力）                                                                                                                                                  |
| code-scanning アラート参照                     | #188 / #189 の most_recent_instance = **`refs/heads/main`（`c38acc9`）**（API 実測。dev 修正済み・マージ後クローズ見込み）。Dependabot open 0                                                                                                                  |
| native #506 artifact                           | bin-linux / bin-macos / bin-windows / bin-windows-arm64 の 4 件（5 ターゲット × 2 flavour 10 本）を API で確認                                                                                                                                                 |
| 「run 2」の historical 突合                    | native run #2 `35869875819` = **failure**（2026-09-23 13:50Z）。5 ターゲット全成功は run #4 `35871253562`（`81854f5`・BENCH §5）。fuzz-long 側の訂正は §8 / MEMO §9.1                                                                                          |
| モジュール数 / ルート数                        | py/ **18 モジュール**（README 16 → 18 訂正）・ルート **42**（get 24 / post 14 / put 2 / delete 2 = README 主張と一致）                                                                                                                                         |
| README 修正の機械照合                          | 置換は assert 付き完全一致（zh 導入文 2 行・モジュール数 4 箇所・構造ツリー 4 箇所）。prettier --check 緑                                                                                                                                                      |
| 内部段階識別子の走査                           | 正規化後の追跡ファイル全体で一致 **0**（git grep 実測）                                                                                                                                                                                                        |
| Axum / utoipa サイズプローブ（現行版・再実測） | pyo3 基準 323,472 B / +utoipa 505,896 B / +axum live 1,675,448 B / swagger-ui 5,769,648 B（実 listen・機能出力検証済み。詳細は MEMO §10.3）                                                                                                                    |
| ComfyUI master 一次確認                        | `server.py` 1,620 行取得: 単一 aiohttp app（L296）・middlewares（L282–293）・add_routes（L1354）・TLS（L1547–1548）・TCPSite（L1566）                                                                                                                          |

## 10. ツールチェーン系統 厳密再精査セッション（2026-12-09、dev tip `de51e9b` 起点）の実測結果

対象は旧計画書のツールチェーン現代化・設定統合系統（アップロード preflight ハッシュ／
プレビュー WebP／プレビュー取得 aiohttp／CI ツールチェーン固定／設定統合）。
変更は `py/`×2・`tests/`×5・`native/`（lock 2・NOTICE・Rust コメント 2）・`pyproject.toml`・
`.github/dependabot.yml`・README×4・`Agent/*`。出荷バイナリ 10 本・`web/`・`src/`・
ワークフロー 7 本は無変更。実装修正 3 件と設定/記述同期 5 件の詳細は MEMO §11。

実行環境: Debian 13 / 64 vCPU / 247 GiB RAM（本次セッションのサンドボックス。§8 の
8 vCPU 機とも別物）。Python 3.13.5（.venv）/ Node 26.10.0 / pnpm 12.8.1 / Rust stable
1.100.1 / uv 0.12.10（front のゲートは CI ピンと同一版。pytest は 3.13 で実行 —
abi3-py312 床のため出荷経路は同一）。

| 検査                                    | 結果（実測）                                                                                                                                                                                                                     |
| --------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| pytest（成果物あり）                    | **603 passed / 0 failed**（変更前 594。新規 +9: 含 dependabot/mypy/fuzz-lock ガード）                                                                                                                                            |
| pytest（成果物なしモード）              | **448 passed / 154 skipped**（native/bin を退けて実行。作業ツリーへの空ディレクトリ漏れはフィクスチャ修正で 0 を再実測）                                                                                                         |
| Ruff check / format                     | 0.17.5（CI ピン）0 件 / 58 ファイル済み整形                                                                                                                                                                                      |
| mypy                                    | 2.4.1・**18 ソースファイル** 0 件（pyproject へ追記。新設の網羅性ガードと集合一致）                                                                                                                                              |
| 変異プローブ（本次 16+7 件）            | Python 網: 初回 CAUGHT 11/16・SURVIVED 5 → 充填後 **全 CAUGHT 再実測**（still-ICC は呼び箇所・icc 由来の 2 変異とも）、修正同期テスト 3 件も除去変異 CAUGHT 実測                                                                 |
| cargo fmt / clippy / check              | stable 1.100.1 で 0 件（clippy は `--workspace --all-targets --all-features -- -D warnings` = native-test と同一呼び出し）                                                                                                       |
| cargo test -p znn-codec                 | **210 passed / 0 failed**（unit 206 + extended_band 4）— fuzz lock 再解決後も緑                                                                                                                                                  |
| fuzz ↔ native lock                      | 共有 130 クレート全一致（修正前 17 クレート漂移: zenwebp 0.4.4/0.4.6・serde_json 1.0.151/1.0.157 ほか。`cargo metadata` 解決 OK）                                                                                                |
| zenwebp 一次確認                        | crates.io API 2026-12-09: 0.4.6 = max_stable/newest（published 2026-10-24）、0.4.5 yanked、`From<u16> for LoopCount`: 0→Forever（ソース実査）                                                                                    |
| WebP コンテナ相互運用                   | zenwebp 出力 ANMF/ANIM = PIL/libwebp 出力と同バイトレイアウト（dur payload[12:15]・loop payload[4:6] を両者で実測一致）、PIL が zenwebp アニメ出力の全フレーム・色を正しくデコード                                               |
| vue-tsc / ESLint / Stylelint / Prettier | Node 26.10.0・pnpm 12.8.1（CI と同一）で 0 件（Stylelint は 18.0.0 実版。README の 17 主張を同期）                                                                                                                               |
| dependency-cruiser / fallow             | 0 件（140 モジュール / 427 依存）/ exit 0（既知の note のみ）                                                                                                                                                                    |
| Vite production build                   | 成功。差分は `web/version.yaml` build_time のみ → 規程どおり復元（コミット同梱なし）                                                                                                                                             |
| render-bench（Node 26）                 | gates **PASS**: keystroke p95 1.37 ms ≤ 16 ms・c1 ×3.3・c2 numeric hoist ×25.2・既定 localeCompare 維持 ×2.24・ツリー parity/validator 緑                                                                                        |
| zizmor 1.31.1（CI ピン）`--offline`     | **No findings（16 ignored / 50 suppressed）** = baseline 同数。dependabot.yml 単体も No findings                                                                                                                                 |
| actionlint 1.7.7                        | 既知の `windows-11-vs2026-arm` ラベル未収録 5 件のみ（新規 0）                                                                                                                                                                   |
| actions タグ検証                        | checkout 3d3c42e=v7.0.1 / setup-node 949feb2=v7.1.0 / setup-python 6d4fd22=v7.1.0 / upload-artifact cf430e0=v7.0.2 / download-artifact 9000827=v8.0.2 / pnpm-action 73e4699=v6.1.1 / setup-uv 68559e9=v10.3.3（GitHub API 実測） |
| Markdown リンク走査                     | 全追跡 .md の相対リンクで実体缺失 0（修正前: MEMO の environment-report-2 のみ）                                                                                                                                                 |
| GitHub Actions                          | dependabot cargo entry 1 件追加（fuzz ディレクトリ）。ワークフロー無変更のため dev push で CI/native/Security が自動実行。結果確認は次ターン（ユーザー指示）                                                                     |

## 11. ツールチェーン系統 独立再精査セッション（2026-12-10、dev tip `9a357b0` 起点）の実測結果

対象は旧計画書のツールチェーン現代化・設定統合系統（8 項目）と、
§10 セッションが投じた修正コミット 3 件（`a2532bc` / `6756976` / `766a1fe`）の
独立検証。変更は `py/utils.py`（アニメ予算ガード + docstring）・`py/native.py`
（注釈）・`native/crates/mm-core/src/lib.rs`（doc コメント）・`tests/test_http.py`
（Windows 非互換アサーション修正）・`tests/test_upload.py`（転送段契約テスト +1）・
`tests/test_webp.py`（予算テスト +2）。出荷バイナリ 10 本・`web/`・`src/`・
ワークフロー 7 本・dependabot 設定は無変更。詳細は MEMO §12。

実行環境: Debian 系 / 64 vCPU / 247 GiB RAM。Python 3.13.5（.venv・uv sync
--frozen）/ Node 26.10.0 / pnpm 12.8.1（corepack・packageManager ピン）/
rustc stable 1.100.1（CI の native-test 実走版と同一）/ uv 0.12.10 / ruff 0.17.5 /
mypy 2.4.1。

| 検査                                       | 結果（実測）                                                                                                                                                                                                                                                                                                          |
| ------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| GitHub API: dev tip `9a357b0` の実走       | CI #593 success / Security #283 success / **native #509 failure**（Windows integration 3 セル・pytest 段 `1 failed, 593 passed, 9 skipped` ×3 — 失敗テストは 3 セルとも `test_resolve_local_preview_refuses_traversal`）。#508（`de51e9b`）failure は macOS 2 job cancelled（インフラ側）、#507 は run 全体 cancelled |
| pytest（修正後・成果物あり）               | **606 passed / 0 failed**（変更前 603。新規 +3: 転送段エラー契約・アニメ予算拒否・native 定数鏡像）                                                                                                                                                                                                                   |
| 変異プローブ（§11 修正の独立再実測 11 件） | M1 containment 除去 / M2b preflight 契約除去 / M3・M3b プール差し替え ×2 / M4 data: 拒否除去 / M5・M5b ICC 除去 ×2 / M8 timeout 変更 / M11 duration 固定化 / M12 loop 固定化 = **10 CAUGHT・1 SURVIVED**（M10 転送段契約除去 → 12.3 で充填し CAUGHT 再実測）                                                          |
| 変異プローブ（本次修正 6 件）              | M13 ガード呼び出し除去 / M14・M15 予算定数ドリフト ×2 / M10 転送段契約除去 / M16 status 反転除去 / M17 per-frame 分岐除去 = **全 CAUGHT**                                                                                                                                                                             |
| Windows 修正の構造検証                     | 比較式を生産側の `join_path` 呼び出しと同一構成に変更（区切り正規化の等値が構成上成立）。同セルで `_resolve_local_preview` を実走する既存テスト（local 分岐）が #509 の Windows で green だったことが実装側の Windows 動作を実証                                                                                      |
| Ruff check / format                        | 0.17.5（CI ピン）0 件 / 47 ファイル済み整形                                                                                                                                                                                                                                                                           |
| mypy                                       | 2.4.1・18 ソースファイル 0 件                                                                                                                                                                                                                                                                                         |
| cargo fmt / check                          | stable 1.100.1 で 0 件（lib.rs は doc コメントのみ変更。clippy/test は変更前のフル実行で緑 — 12.2/12.4 の変更は Python とコメントのみで Rust コード生成に影響なし）                                                                                                                                                   |
| cargo test -p znn-codec                    | **210 passed / 0 failed**（unit 206 + extended_band 4）                                                                                                                                                                                                                                                               |
| cargo build --release -p mm-core           | 4,129,136 B ≤ 5 MiB（出荷 linux-x86_64 と同サイズ・コミット済みバイナリは不変更）                                                                                                                                                                                                                                     |
| vue-tsc / ESLint / Stylelint / Prettier    | Node 26.10.0・pnpm 12.8.1（CI と同一）で 0 件（前端無変更の再確認）                                                                                                                                                                                                                                                   |
| dependency-cruiser / fallow dead・dupes    | 0 violations（140 modules / 427 deps）/ exit 0（既知 note のみ）                                                                                                                                                                                                                                                      |
| Vite production build                      | 成功。差分は `web/version.yaml` の build_time のみ → 規程どおり復元（コミット同梱なし）                                                                                                                                                                                                                               |
| 出荷バイナリ 10 本の検証器実走             | `scripts/verify_native_binary.py <tag> <file>` を 10 タグ×10 本へ適用 → **全件 exit 0**（linux-x86_64 の GLIBC 床 2.28・fat Mach-O 両スライス・PE flavour 別 forwarder を含む）                                                                                                                                       |
| zenwebp 一次確認（0.4.6 registry ソース）  | `Limits::default()` = max_width/height 16384・max_total_pixels 100 Mpx・max_frame_count 10,000・max_file_size 100 MB・**max_memory 1 GiB**。`AnimationDecoder::decode_all` の retained 合計チェック（#78）が max_memory を適用。両 Cargo.lock の解決版 0.4.6・NOTICE 記載と一致                                       |
| action ピン SHA↔タグ API 再検証            | 11/11 一致（checkout v7.0.1・setup-node v7.1.0・setup-python v7.1.0・upload-artifact v7.0.2・download-artifact v8.0.2・setup-uv v10.3.3・pnpm-action v6.1.1・rust-cache v2.9.3・gitleaks v3.0.0・zizmor-action v0.8.1・osv-scanner v2.7.1）                                                                           |
| uv.lock 整合                               | pyproject の宣言と lock 解決版を全点照合（ruff 0.17.5・mypy 2.4.1・pytest-asyncio 1.5.0・filelock 4.3.0・hub 系 floor 充足）。`uv lock --check` の失敗はミラー既定 + lock revision 差の環境誤報（MEMO §12.5 — lock は復元済み・無変更）                                                                               |
| GitHub Actions                             | 設定変更不要（3 ワークフローとも dev push 自動受信。zizmor 再走査不要 — ワークフロー無変更）。`delete_branch_on_merge=true` はユーザー専任のまま                                                                                                                                                                      |

## 12. ツールチェーン系統 第 2 厳密精査セッション（2026-12-10、dev tip `9a357b0`）の実測結果

対象は旧計画書のツールチェーン現代化・設定統合系統（アップロード preflight ハッシュ／
プレビュー WebP／プレビュー取得 aiohttp／Node・Ruff・uv・mypy／設定全面見直し）の**第 2 パス**。
変更は `py/utils.py`（1 箇所のクランプ）・`tests/`×5（新規 17 テスト）・
`native/crates/znn-codec/fuzz/corpus/webp_decode/`（新規 18 シード）・`.gitattributes`・
`.dependency-cruiser.mjs`（コメント）・`.gitleaks.toml`（コメント）・
`src/utils/modelFilter.ts`（コメント）・`Agent/*`。出荷バイナリ 10 本・`web/` バンドル・
ワークフロー 7 本・Rust ソース・依存 lock 3 本は無変更。詳細は MEMO §13。

実行環境: Debian 13 / Python 3.13.5（`uv sync --frozen` の .venv）/ Node 26.10.0（nodejs.org
公式 tarball を /opt へ展開）/ pnpm 12.8.1（corepack）/ Rust stable 1.100.1 / uv 0.12.10。
フロントのゲートは CI ピンと同一版。プリビルド `mm_core 0.4.0+def30c127`（api_version 6）。

| 検査                                        | 結果（実測）                                                                                                                                                                                                                                                                                                                                      |
| ------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| pytest（成果物あり）                        | **620 passed / 0 failed**（変更前 603。新規 +17）                                                                                                                                                                                                                                                                                                 |
| pytest（成果物なしモード）                  | **461 passed / 159 skipped**（`native/bin` を退けて実行。変更前は 448/154。作業ツリーへの空ディレクトリ漏れ 0）                                                                                                                                                                                                                                   |
| 対象モジュールの単独実行                    | webp 16 / http 47 / upload 15 / distribution 39 / native-workflow-contract 30 = 全緑（収集順依存なし）                                                                                                                                                                                                                                            |
| Ruff check / format                         | 0.17.5（CI ピン）で 0 件 / 58 ファイル済み整形（新規テストに RUF005 が 1 件出て iterable unpacking へ修正）                                                                                                                                                                                                                                       |
| mypy                                        | 2.4.1、**18 ソースファイル** 0 件                                                                                                                                                                                                                                                                                                                 |
| 変異プローブ（本次 42 件）                  | 初回 **SURVIVED 20 ＋ パターン不一致 3**。パターン修正＋テスト充填後に **CAUGHT 35 / SURVIVED 7**（生存 7 件は等価変異 4・文書化された設計選択 1・調整定数 2 として MEMO §13.6 に記録）                                                                                                                                                           |
| 新設ガードの発火確認                        | 計画識別子走査: 3 パターンそれぞれの植え込みで FAILED → 除去で passed。fuzz 4 者契約: コーパス退避／matrix 削除／smoke ループ削除／未宣言ターゲット追加の **4 変異すべて CAUGHT** → 復元後 30 passed                                                                                                                                              |
| APNG ループ回数クランプ（実装修正の検証）   | `loop` = 0 / 3 / 65535 は ANIM チャンクへ**そのまま**、65536 / 70000 / 0xFFFFFFFF は **65535** へ。修正前は 70000 で `OverflowError: number too large to fit in target type` → historical wording に包まれプレビュー消失                                                                                                                          |
| fuzz シードの有効性                         | 18 本のうち **`decode_still` Ok 13 / `decode_animation` Ok 3**（PIL も同一にデコード）、敵対的 5 本は拒否路。**RIFF サイズ偽装 2 本は zenwebp Ok / PIL Err** の差分（デコーダ間の寛容度の差）                                                                                                                                                     |
| cargo fmt / clippy / check                  | stable 1.100.1 で 0 件（clippy は `--workspace --all-targets --all-features -- -D warnings` = native-test と同一呼び出し）                                                                                                                                                                                                                        |
| cargo test                                  | `znn-codec` **206 + 4 passed** / `mm-core --no-default-features` **5 passed**                                                                                                                                                                                                                                                                     |
| vue-tsc / ESLint / Stylelint / Prettier     | Node 26.10.0・pnpm 12.8.1（CI と同一）で 0 件（Stylelint 18.0.0）                                                                                                                                                                                                                                                                                 |
| dependency-cruiser / fallow                 | 0 件（140 モジュール / 427 依存）/ exit 0（既知の note・clone group 1 件のみ）                                                                                                                                                                                                                                                                    |
| render-bench（Node 26.10.0）                | gates **PASS**: keystroke p95 1.34 ms ≤ 16 ms・c1 ×3.42・c2 numeric hoist ×25.3・**既定 localeCompare 維持 ×2.35**・tree parity/validator 緑（証跡 /tmp/front_render.json）                                                                                                                                                                       |
| Vite production build                       | `src/utils/modelFilter.ts` のコメント変更後、**`manager.js` はバイト同一**。差分は `web/version.yaml` の `build_time` のみ → 規程どおり復元（コミット同梱なし）                                                                                                                                                                                   |
| zizmor 1.31.1（CI ピン）`--offline .github` | **No findings（16 ignored / 50 suppressed）** = §10 の baseline と同数（ワークフロー無変更なので行スコープ ignore の再ポイント不要）                                                                                                                                                                                                              |
| actions ピン 10 本の SHA↔タグ               | **GitHub API で本日全件一致**（checkout v7.0.1 / setup-node v7.1.0 / setup-python v7.1.0 / upload-artifact v7.0.2 / download-artifact v8.0.2 / pnpm-action v6.1.1 / setup-uv v10.3.3 / rust-cache v2.9.3 / gitleaks v3.0.0 / zizmor-action v0.8.1）                                                                                               |
| zenwebp / serde_json の版数主張             | crates.io API 2026-12-10: zenwebp **0.4.6** = max_stable/newest（0.4.5 yanked）で `native/NOTICE` の主張と一致。`serde_json` は出荷/fuzz 両 lock とも **1.0.157**                                                                                                                                                                                 |
| uv 導入層の整合                             | `uv lock --check` = **exit 0**（`pyproject.toml` に対して up-to-date）。`uv audit --preview-features audit-command` = **exit 0 / 60 packages, no known vulnerabilities**（フラグ無しでは experimental 警告 → 依然 preview）                                                                                                                       |
| `UV_MALWARE_CHECK` の一次確認               | uv 0.12.10 の binary 内に当該 env 名とエラー文言（"Malware detected … aborting sync. Set `UV_MALWARE_CHECK=0` to bypass"）を確認、pip オプション表に `malware-check` が存在 → workflow の主張は現行も真                                                                                                                                           |
| 内部計画識別子の走査                        | 修正前は追跡テキストツリーに **6 件**（テスト関数名 1・docstring の項目番号 5）。修正後 **0 件**を新設ガードで機械固定（走査 361 テキストファイル）                                                                                                                                                                                               |
| 廃止 MEMO 節番号への死んだ参照              | `tests/` の 5 箇所を実在識別子/git 履歴参照へ置換。残る `§` 参照は BENCH の実在節（§4.3 / §9 / §11）のみ                                                                                                                                                                                                                                          |
| 環境起因の注意                              | ミラー index を指す `UV_INDEX_URL` 下で `uv sync` が **`uv.lock` を書き換えた**（pypi.org → mirror、revision 5 → 3）ため `git checkout -- uv.lock` で復元。ツール出力チャネルへの偽クレデンシャル注入を 1 件検出し、`od -c` / `wc -c` / `sha256sum` / base64 / AST の長さがすべて異なることで**リポジトリ側に実体が無い**ことを確認（MEMO §13.8） |
| GitHub Actions                              | **新規設定追加は不要**（ワークフロー・トリガー・permissions・dependabot 5 エントリとも無変更）。dev push で CI / native / Security が自動実行される。結果確認は次ターン（ユーザー指示）                                                                                                                                                           |

## 13. 第 3 並行セッション統合と最終ギャップ充填（2026-12-10、dev tip `317f4f3`）の実測結果

§12 のセッション（`c8ed6d6`）と §12/§13 の統合後 tip（`317f4f3`）を順に検知し、
重複を放棄して独自修正のみを再適用した統合記録（MEMO §14）。変更は
`tests/test_http.py`・`tests/test_upload.py`・`tests/test_distribution.py`（新規 4 本）・
`eslint.config.js`・`.gitattributes`・`py/native.py`／`native/crates/mm-core/src/lib.rs`
（api-6 注記の API 列挙補完）・`Agent/MEMO.md` §14／本節。Rust ソースのロジック・
出荷バイナリ 10 本・`web/`・`src/`・ワークフロー 7 本・dependabot 設定は無変更。

実行環境: Debian / 64 vCPU / 247 GiB RAM。Python 3.13.5（`.venv`・
`uv sync --frozen`）/ Node 26.10.0 / pnpm 12.8.1 / Rust stable 1.100.1 /
uv 0.12.10 / mypy 2.4.1 / ruff 0.17.5 / prettier 3.10.1 / ESLint 10.15.0 /
Stylelint 18.0.0 / TypeScript 6.0.3（すべて CI ピンと同一版）。

| 検査                                    | 結果（実測）                                                                                                                                                                                                                                                                                          |
| --------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| pytest（プリビルド成果物あり・統合後）  | **627 passed / 0 failed**（`317f4f3` の 623 + 本次新規 4: ビデオ拡張子チェーン・timeout 表・`notify`・dependabot 結線）                                                                                                                                                                               |
| pytest（成果物なしモード）              | **467 passed / 160 skipped**（native/bin を退けて実行。合計 = 627 で整合。空ディレクトリ漏れ 0・native/bin 復元を git status で確認）                                                                                                                                                                 |
| §12/§13 修正の独立再実測                | 変異 10 件（ギャラリーガード除去/移動・スロット超過分岐・GIF 0 遅延床・cap 境界・rewind 切替・high-water 解除・ハッシュ段報告化・エンコーダ quality・**APNG u16 クランプ除去**）→ **全件 CAUGHT**（相手の新規テストが捕捉）                                                                           |
| 残存ギャップの実測                      | 充填前 SURVIVED 6 件（ビデオ拡張子チェーン 2 リンク・timeout 表 2 件・`notify` 無効化・dependabot entry 削除）→ 充填後 **全件 CAUGHT**                                                                                                                                                                |
| zenwebp 0.4.6 `Limits::default()`       | registry ソース（decoder/limits.rs）独立照合: **max_memory 1 GiB / max_frame_count 10,000 / max_total_pixels 100 Mpx / max_file_size 100 MB / 16384×16384** — §12.2 の主張と逐語一致。webp.rs `MAX_PIXELS` = 64 Mpx 実査一致                                                                          |
| native run #508（48171373591）の診断    | macOS 2 job cancelled の annotation 逐語を API 取得（"The job was not acquired by Runner of type hosted even after multiple attempts" ＋ macOS arm64 容量注記）。22 job success・#509 の macOS 緑 → **インフラ要因の確定**（§12.1 の判断を裏付け）                                                    |
| Ruff check / format                     | 0.17.5（CI ピン）0 件 / 58 ファイル済み整形                                                                                                                                                                                                                                                           |
| mypy                                    | 2.4.1、18 ソースファイル 0 件                                                                                                                                                                                                                                                                         |
| cargo fmt / clippy / test               | stable 1.100.1 で 0 件（clippy は native-test と同一呼び出し。lib.rs doc コメント編集後の再実測）。znn-codec **206+4 passed** / mm-core `--no-default-features` **5 passed**                                                                                                                          |
| vue-tsc / ESLint / Stylelint / Prettier | Node 26.10.0・pnpm 12.8.1（CI と同一）で 0 件                                                                                                                                                                                                                                                         |
| dependency-cruiser / fallow             | 0 violations（140 modules / 427 deps）/ exit 0（既知の note のみ: 9 行 UI ラッパー clone ×2 インスタンス = 「18 lines」表示）                                                                                                                                                                         |
| 内部計画識別子ガード（§13.3 新設）      | 統合後の全ゲート実行で **緑**（本次の追加テスト・設定コメント・本記録がいずれもガード 4 パターンに非抵触。旧 base 上の手動正規化 7 箇所は相手の正規化＋ガードと重複したため放棄 — MEMO §14.1）                                                                                                        |
| action SHA ピン ↔ タグ注記              | **11 本すべて GitHub API で一致**（§13.8 の 10 本＋osv-scanner 再利用ワークフロー v2.7.1 を含む独立再検証）                                                                                                                                                                                           |
| zizmor 1.31.1（CI ピン）`--offline`     | **No findings（16 ignored / 50 suppressed）** = baseline 同数                                                                                                                                                                                                                                         |
| actionlint 1.7.7                        | 既知の `windows-11-vs2026-arm` ラベル未収録 5 件のみ（新規 0）                                                                                                                                                                                                                                        |
| uv.lock                                 | クリーン環境で `uv lock` がバイト同一を再現・`--check` exit 0（§12.5/§13.10 の環境誤報記録を独立再確認）                                                                                                                                                                                              |
| Vite production build                   | tip `9a357b0` で差分 `web/version.yaml` build_time のみ（復元済み）。`c8ed6d6`..本次はビルド入力（src/・vite.config.ts・pyproject.toml ほか web-bundle trigger 集合）に無変更のためバンドル鮮度の結論はそのまま有効（§13.5 の modelFilter.ts はコメントのみで manager.js バイト同一を相手が実測済み） |
| GitHub Actions                          | **設定変更不要**（ワークフロー無変更のため dev push で CI/native/Security が自動実行）。結果確認は次ターン（ユーザー指示）                                                                                                                                                                            |

## 14. ツールチェーン系統 第 3 厳密精査セッション（2026-12-14、dev tip `9b4e592`）の実測結果

| 検査                                    | 結果                                                                                                                                                                                                                                                                                                                                |
| --------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| pytest                                  | **660 passed**（起点 632 → 新規 28 本）。35 warnings（aiohttp の `enable_cleanup_closed` 非推奨通知のみ — CPython 118960 修正済みの既存通知）                                                                                                                                                                                       |
| Ruff check / format                     | ruff **0.17.5**（CI ピン）0 件 / **60 ファイル**済み整形                                                                                                                                                                                                                                                                            |
| mypy                                    | **2.4.1**、18 ソースファイル 0 件                                                                                                                                                                                                                                                                                                   |
| vue-tsc / ESLint / Stylelint / Prettier | Node **26.10.0**・pnpm **12.8.1**（CI と同一）で 0 件。vue-tsc 6.0.3 / ESLint 10.16.0 / Stylelint 18.2.0 / Prettier 3.10.2                                                                                                                                                                                                          |
| dependency-cruiser                      | 0 violations（**141 modules / 431 dependencies**）                                                                                                                                                                                                                                                                                  |
| fallow dead-code / dupes                | 両方 exit 0。dead-code は「No issues found」＋既知の note 2 件。dupes は **22 lines (0.1%)** = 11 行 clone × 2 インスタンス（`DialogHfUpload.vue:336-346` / `DialogUpload.vue:97-107`）— §14.6 の「18 lines」からのドリフトを MEMO §16.4 に記録                                                                                     |
| Vite production build                   | 差分 `web/version.yaml` の `build_time` のみ → 規程どおり復元（`web/` バンドル・`src/` は本次無変更）                                                                                                                                                                                                                               |
| render-bench（CI ゲート）               | **gates PASS** — keystroke p95 1.53 ms（予算 16 ms）・C1 ×2.67・C2 numeric ×24.6・既定 comparator は builtin 維持（localeCompare 0.92 ms vs Collator 2.05 ms）・tensor tree ×33.7・rows parity true                                                                                                                                 |
| cargo fmt / check / clippy              | stable **1.100.1** で 0 件（clippy は native-test と同一呼び出し `--workspace --all-targets --all-features -- -D warnings`）。`cargo check --workspace --locked` は serde 1.0.230 でも exit 0                                                                                                                                       |
| cargo test                              | znn-codec **206 + 統合 4 passed** / mm-core `--no-default-features` **5 passed**                                                                                                                                                                                                                                                    |
| fuzz workspace lock                     | `cargo metadata --locked` exit 0（`--precise 1.0.230` 適用後）。`test_fuzz_lock_matches_the_workspace_lock` 緑                                                                                                                                                                                                                      |
| crates.io sparse index 照合             | `native/Cargo.toml` 宣言 18 crate 全件 + `uv.lock` **61 パッケージ全件**（PyPI JSON API）→ **撤回 0 件**（修正後）。REST API は 403 のため sparse index / PyPI JSON を一次資料とした                                                                                                                                                |
| action SHA ピン ↔ タグ注記              | **11 本すべて GitHub API で一致**（`uses:` 12 行、osv-scanner は 2 行で 1 ピン。再利用ワークフローは `contents` API で当該 SHA への存在も確認）                                                                                                                                                                                     |
| zizmor 1.31.1（CI ピン）`--offline`     | **No findings（16 ignored / 51 suppressed）**。+1 は `info[anonymous-definition]`（`--pedantic` で kind 内訳を照合: informational 2→3、他同数）＝ **全 7 ワークフロー 22 ジョブが共通で持つ既存様式**                                                                                                                               |
| actionlint 1.7.7                        | 既知の `windows-11-vs2026-arm` ラベル未収録 **5 件のみ**（新規 0）                                                                                                                                                                                                                                                                  |
| 撤回 crate ゲート（本次新設）の発火実測 | 修正後 lock → **exit 0**（170 pins scanned）。serde を 1.0.229 へ巻き戻した lock → **exit 1**（`YANKED: serde 1.0.229` を stderr）→ 復元後 exit 0                                                                                                                                                                                   |
| 変異プローブ                            | **95 件**実行 → 生存 44 件 → 実穴 **22 件を充填して CAUGHT 再実測**（残りは等価変異・調整定数・範囲外 — MEMO §16.5）。再実測は 39 probe を 5 バッチで再走し全件 CAUGHT（等価 3 件を除く）                                                                                                                                           |
| アニメ予算の実測（§16.1 の一次証拠）    | 4×4 + 13000×13000（169 Mpx）の 2 ページ TIFF: `_guard_animation_budget` 呼び出し引数 **`(4, 4, 2)` の 1 回のみ** / PIL が歩いた寸法 `[(4,4), (13000,13000)]` / **peak RSS 2,466 MB**（入力 507 MB の 4.9 倍）/ PIL は 169 Mpx で **warning のみ**（error は **178,956,970 px** 超 — 357,913,940 は 4 倍の誤り、§18.6-3 で実測訂正） |
| GitHub Actions                          | **新設 1 件**（security.yml の `crate-yanks` ジョブ）。他のワークフロー・トリガー・permissions・dependabot は無変更。実走結果の確認は次ターン（ユーザー指示）                                                                                                                                                                       |

## 15. Windows ARM64 配布系統 厳密精査セッション（2026-12-14、dev tip `9b4e592` 起点）の実測結果

Windows ARM64 ネイティブ配布（`windows-arm64` / `windows-arm64t`）とその周辺結線の
厳密精査。実装修正 0 件・テスト網の穴 11 群の充填（新規 27 テスト）・記述の実測更新
6 箇所・**並行セッション（MEMO §16）の新規テスト 1 本の成果物なしモード赤の修正**。
変更は `tests/`×5・`.github/workflows/native.yml`（コメントのみ）・
`.github/zizmor.yml`（行スコープ ignore 4 本の再導出）・`README*`×4・
`native/bin/README.md`・`Agent/MEMO.md` §17／本節。Rust ソース・出荷バイナリ 10 本・
`web/`・`src/`・py/・ワークフローの job/step/trigger/permissions は無変更。
同一起点 `9b4e592` から並走した §16（ツールチェーン系統 第 3 厳密精査）を
rebase で統合しており、下表の最終実測は**統合ツリー**での値。

実行環境: Debian / Python 3.13.5（`.venv`・`uv sync --frozen`）/ uv 0.12.10 /
ruff 0.17.5 / mypy 2.4.1 / pytest 9.2.0 / Node 20.19.2 / pnpm 12.8.1 /
prettier 3.10.2 / zizmor 1.31.1（いずれも CI ピンと同一版。Node のみ CI の 26 でない
— 下記）。

| 検査                                | 結果（実測）                                                                                                                                                                                                                                                                                                                                                   |
| ----------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| pytest（統合ツリー・成果物あり）    | **687 passed / 0 failed / 0 skipped**（起点 632 + 本次新規 27 + §16 の 28）                                                                                                                                                                                                                                                                                    |
| pytest（統合ツリー・成果物なし）    | **522 passed / 165 skipped = 687**（`native/bin` を退けて実行、合計が成果物ありと一致。復元後の `git status` で native/bin の無変更を確認）。§16 の新規 1 本が**赤**だった → §17.6 の修正で緑（修正前は 1 failed / 494 passed / 165 skipped。起点 `9b4e592` 単体・§16 単体 `6460da9` の両方で再現を実測し rebase 起因でないことを確認）                        |
| §16 テスト修正の捕捉力再実測        | `notify(0,…)` 除去 / `notify(size,…)` 除去 / `streams_upload_progress = True` 反転 / 装飾ハッシュ段の `except` 除去 → **4 件すべて CAUGHT**（engine 注入がテストを甘くしていないことを実測）                                                                                                                                                                   |     |
| 変異テスト（本次キャンペーン）      | **124 件適用 → 118 CAUGHT / 6 等価変異**（§17.4 の判定表）。対象: `py/native.py`・`scripts/verify_native_binary.py`・`scripts/build-native.sh`・`scripts/bench/front/cross_check.py`・`.github/workflows/native.yml`（ARM64 job / import 行列 / size-budget / publish / integration staging）                                                                  |
| 充填した生存変異                    | 11 群 → **全件 CAUGHT を再実測**（パス修飾 DLL 名・delay stride 32・directory count ガード・optional header 長さガード・PE32 magic・DLL 名終端 NUL・`machine()` 空文字列・GIL スモークの PYTHONPATH 4 job・import 行列の flavour/version 結線・import 行列の download 名・Windows uname 4 綴り）                                                               |
| 実 PE バイトの直接照合              | 出荷 4 本（x86_64/arm64 × GIL/t）の import 表を検証器パーサで走査: Python 系は各 1 本のみ（`python3.dll` / `python3t.dll`）、他は kernel32 / ntdll / vcruntime140 / bcryptprimitives / userenv / api-ms-win-*。dir[13]（delay）は 4 本すべて 0/0                                                                                                               |
| delay-import 名オフセットの一次照合 | Windows SDK `_IMAGE_DELAYLOAD_DESCRIPTOR`（Attributes→DllNameRVA、32 B）と explorer.exe の実ダンプ（先頭語 0x00000001 = dlattrRva、第 2 語 = 名前 RVA → `WINMM.dll`）で **オフセット 4** を確認。実装は正しい（修正しない）                                                                                                                                    |
| `struct.error` の型階級             | MRO 実測 `struct.error → Exception`（**`ValueError` のサブクラスではない**）→ `check_pe` の `except ValueError` は救えない。長さガード 2 本が traceback 脱出防止として load-bearing であることを実測で確定                                                                                                                                                     |
| 10 成果物合計の実測                 | `git ls-tree -r -l -- native/bin` @ 現 tip: **43,777,608 B = 41.7496 MiB**（40 MiB 目安を **1,834,568 B = 1.75 MiB = 4.37 %** 超過）。ARM64 2 本 = 3,468,288 + 3,465,216 = **6,933,504 B**。経過 43,775,112 B（602ad96）/ 43,761,800 B（run 46445656066）/ 43,766,408 B（c38acc9）/ 43,770,408 B（848851a）                                                    |
| 公式 `zipnn` クロス検証の実行場所   | `integration` の当該ステップは `if: matrix.tag == 'linux-x86_64'` = **ubuntu セル専用**（native.yml job 注释・docs/BENCH.md・native/README.md・scripts/bench/README.md と一致）。4 言語 README の「3 OS で実行」表記を訂正                                                                                                                                     |
| Ruff check / format                 | 0.17.5（CI ピン）0 件 / **60 ファイル**済み整形（統合ツリー）                                                                                                                                                                                                                                                                                                  |
| mypy                                | 2.4.1、**18 ソースファイル** 0 件                                                                                                                                                                                                                                                                                                                              |
| Prettier `--check`                  | 3.10.2、全ファイル適合（`Agent/MEMO.md` の表整形を含む）                                                                                                                                                                                                                                                                                                       |
| vue-tsc（`pnpm typecheck`）         | 0 件（統合ツリー）                                                                                                                                                                                                                                                                                                                                             |
| ESLint（`pnpm lint`）               | 0 件                                                                                                                                                                                                                                                                                                                                                           |
| Stylelint / dependency-cruiser      | **本環境では未実行** — Node 20.19.2 で、両ツールが要求する Node 22/24/26 未満（`engines` 不一致で終了）。本次は `src/`・CSS・import グラフに無変更のため影響なし。CI の Node 26 で確認する                                                                                                                                                                     |
| cargo fmt / clippy / test           | **本環境に Rust ツールチェーンが無い**ため未実行（`pnpm install` 同様に sandbox 制約）。本次は Rust ソース無変更。native-test ジョブで確認                                                                                                                                                                                                                     |
| zizmor 1.31.1（CI ピン）`--offline` | 本次単独ツリー **No findings（16 ignored / 50 suppressed）** → 統合ツリー **No findings（16 ignored / 51 suppressed）**（+1 は §16 の security.yml 追加に伴う既存様式の informational）。行スコープ ignore は native.yml コメント +1 行で下流 4 本が drifted → 機械ガードが赤で検出 → 再導出（1211→1212, 1452→1453, 1546→1547, 1558→1559）。統合後も同テスト緑 |
| `bash -n scripts/build-native.sh`   | 構文 0 件（本次は `scripts/build-native.sh` 無変更）                                                                                                                                                                                                                                                                                                           |
| 内部計画識別子ガード                | **緑**（本次の MEMO §17・verification §14・新規テストが走査 4 パターンに非抵触であることを実行で確認）                                                                                                                                                                                                                                                         |
| GitHub Actions                      | **設定変更不要**（ワークフローの job/step/trigger/permissions 無変更のため dev push で CI/native/Security/web-bundle が自動実行）。`dev` ブランチは PR #163 マージ時に削除されていたため main 起点で再作成・push。結果確認は次ターン（ユーザー指示）                                                                                                           |

## 16. ツールチェーン系統 第 5 厳密精査と第 3 並行セッション統合（2026-12-14、dev tip `9b4e592`）の実測結果

対象は旧計画書のツールチェーン現代化・設定統合系統（8 項目・項目番号は
§13.3 の恒久ガードが引用自体を弾くため §13/§14 と同じ自己完結表現）と、
§11–§14 の 4 セッションが投じた修正コミット群の現行ツリー。
作業中に remote dev が 3 コミット（`84c50b9` / `79892a9` / `6460da9`）
前進したことを検知し rebase 統合した（重複 6 件は相手の版を尊重して放棄、
MEMO §18.4）。変更は `py/utils.py`（実装修正 1）・`py/http_client.py`（注記）・
`native/Cargo.toml`・`native/crates/mm-core/src/lib.rs`（コメント）・
`native/crates/znn-codec/src/webp.rs`（Rust テスト 2）・`.fallowrc.json`
（コメント）・`.github/workflows/ci.yml`（**新ジョブ**）・`tests/`×6
（新規 12 本 + 作り直し 1 本 + 実記述訂正 6 箇所）・`Agent/*`。
**出荷バイナリ 10 本・`web/`・`src/` は無変更。**

実行環境: Debian 系 / Python 3.13.5（`uv venv`）+ **CI 同一構成の別 venv**
（Python 3.12・requirements.txt + pytest/pytest-asyncio/aiohttp/pyyaml/
requests/pillow のみ・torch/numpy/safetensors **無し**）/ Node **26.10.0**
（既定は v20.19.2 のため公式 tarball を取得して実走）/ pnpm 12.8.1 /
rustc **stable 1.100.1**（rustup で新規導入・CI の native-test と同一版）/
ruff **0.17.5**（CI ピン）/ mypy 2.4.1 / zizmor **1.31.1**（CI ピン）/
actionlint **1.7.7**。

| 検査                                    | 結果（実測）                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| --------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **本命（実装修正）**                    | **0 遅延のアニメ WebP プレビューが 1 ms で暴走**（GIF 脚は 100 ms）。同一パイプライン実測: GIF `[0,0,0] → [100,100,100]` / WebP `[0,0,200] → [1,1,200]`（修正前）。`_DEFAULT_FRAME_DURATION_MS = 100` を新設し**両脚が共有**へ。修正後 `[0,0,200] → [100,100,200]`・非 0 は逐語保持（`[40,60,250]`・`[1,5,10]` を実測）。一次根拠: WebP container specification 逐語・zenwebp 0.4.6 registry ソース（`push_encoded_frame` / `decode_all`）・PIL 13.0.0 での再現                                                                                                                                                                                  |
| **プローブ台本の欠陥（自己検出）**      | 変異プローブが `sys.executable`（システム python3 = **pytest-asyncio 無し**）で pytest を起動しており `tests/test_http.py` が**コレクション段階でエラー** → 全 CAUGHT が**偽陽性**だった。誤台本 spec1 = caught 64 / survived 4、**正しい台本 = caught 46 / survived 21**。台本へ (a) 仮想環境ピン (b) **無変異 pre-flight 必須（緑でなければ ABORT）** を恒久追加（MEMO §18.2）                                                                                                                                                                                                                                                                 |
| 変異実測（本次・正しい台本）            | spec1 67 / spec2 43 / spec3 14 / spec4b 8 / spec5（Rust）8 / spec6 15 / spec7 16 / spec8 12 / spec9 8 件。**pre-flight 全緑を実測**（tests 637・test_http 50→61・test_webp 22→26・test_upload 17→26・test_native_loader 27・test_native_workflow_contract 30→32）。**統合後の再実測: spec3 12/14・spec7 15/16・spec8 11/12・spec4b 7/8・spec9 8/8 — 生存は全て等価変異か意図した非発火**（MEMO §18.6）                                                                                                                                                                                                                                           |
| pytest（成果物あり・仮想環境）          | **704 passed / 0 failed**（起点 632 → +72。うち並行セッション §16/§17 で +51、本次 +21）                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| pytest（成果物なしモード）              | **534 passed / 170 skipped**（合計 704 で整合）。**修正前は 1 failed / 504 / 170** — 並行セッションの `test_ms_backend_brackets_the_opaque_transfer_with_two_boundaries` が進捗列を無条件 5 要素で等値比較し、成果物なしでは cosmetic hash pass が開始報告の直後へ raise して 4 要素になるため（**CI では原理的に見えない**）。**並行セッションの `c4ebe80` が `_sha256_of_file` を注入して解消**（本次の「期待値をモードで分岐」は両モードで決定論的になる相手の解が強いため放棄・MEMO §18.4）                                                                                                                                                  |
| pytest（**CI 同一構成**・別 venv）      | 成果物あり **676 passed / 1 skipped**・成果物なし **507 passed / 170 skipped**（どちらも exit 0）。新ジョブの実測根拠                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| **新 CI ジョブ `verify-no-native`**     | 文書化済みのデグレード環境構成（バイナリの無いプラットフォーム）を実証する **約 170 本の skip 系テスト**を実行するジョブが**一つも無かった**（dev/main は 10 本をコミット済み・native.yml integration は必ずビルド済み）ため `ci.yml` 末尾へ新設。`rm -rf native/bin` → pytest → `grep -qE '[1-9][0-9]* skipped'`（本当にデグレードしたかの機械検査）・`set -o pipefail`（GitHub の built-in bash は pipefail 無し）・`continue-on-error` 無し・`verify` と同一 interpreter/依存リスト/SHA ピン。**恒久テスト 2 本 + 変異 8 件 全 CAUGHT**                                                                                                       |
| Ruff check / format                     | **0.17.5（CI ピン）**で 0 件・60 ファイル済み整形。なおシステムの ruff は **0.11.2** で、廃止済み **UP038** を `tests/test_http.py`（既存コード）で報告し husky pre-commit が赤くなる（仮想環境を PATH へ載せると解消・リポジトリ側の欠陥ではない）                                                                                                                                                                                                                                                                                                                                                                                              |
| mypy                                    | 2.4.1・**18 ソースファイル** 0 件                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| cargo fmt / clippy / test               | stable **1.100.1** で `cargo fmt --all -- --check` 0 件・`cargo clippy --workspace --all-targets --all-features -- -D warnings` **0 件**・`cargo test -p znn-codec` **208 + 4 passed**（206+4 → +2）・`cargo test -p mm-core --no-default-features` **5 passed**                                                                                                                                                                                                                                                                                                                                                                                 |
| vue-tsc / ESLint / Stylelint / Prettier | Node **26.10.0**・pnpm 12.8.1（CI と同一）で 0 件。Node 20 では stylelint 18.2.0 が `Set.prototype.union` 不在で `TypeError: deprecatedHtmlTypeSelectors.union is not a function`（§10.1 の再確認）                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| dependency-cruiser / fallow             | 0 violations（**141 modules / 431 dependencies**）/ `fallow:dead`「No issues found」・`fallow:dupes` exit 0（clone group 1 件 = **22 lines**、`src/components/DialogHfUpload.vue:336-346` / `src/components/DialogUpload.vue:97-107` の 11 行 ×2）。**§1 の「140/427」「18 lines」は dependency-cruiser 18.7.2→18.9.0・fallow 3.43.1→3.54.0（`dd1ad84`）によるツール側の変化**で、`src/` は `abe3f24` 以降無変更（並行セッションも同一判断・§1 は日付付き記録のため不変）                                                                                                                                                                        |
| render-bench（Node 26）                 | 本次は `src/` 無変更のため**再生成せず**（`web/` バンドルは tip のまま鮮度維持）。`web-bundle.yml` の trigger 集合（`src/`・`vite.config.ts`・`pyproject.toml` ほか）に無変更                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| 内部計画識別子ガード（§13.3 新設）      | **緑**。本次は**記録自身が項目番号の引用で発火**（MEMO/verification 計 6 箇所）→ §13/§14 と同じ自己完結表現へ書き直して緑を再実測。**ガードは予告どおり機能した**                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| zenwebp 版数主張（新設ガード）          | crates.io API 実測（2026-12-14）: **max_stable = 0.5.0**（2026-12-10 publish）・0.4.6 = Cargo.lock 実解決・0.4.5 yanked 依然真。`native/Cargo.toml` の 3 区分書き分けは**並行セッションが先行修正済み**なので文言を尊重し機械ガード 2 本への参照のみ append。`test_zenwebp_version_claims_match_the_resolved_lock` 新設・**変異 8 件 = 7 CAUGHT / 1 件は意図した非発火**（proximity window 版は正しい注記に誤爆することを実測し語順 2 パターンの等号検査へ作り直し）                                                                                                                                                                             |
| fuzz コーパス実測                       | `fuzz/corpus/webp_decode/` 18 本を現行プリビルド（api 6・core 0.4.0+84ae60e86）で再実行: `decode_still` **13 Ok**・`decode_animation` **3 Ok**・両方拒否 **5**（§13.2 の主張と**逐語一致・漂移なし**）                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `hash_file` ゴールデン再実測            | 空 / 1 B / 1 MiB+1 / 乱数 3 MiB の 4 点で `mm_core.hash_file(["SHA256"])` == `hashlib.sha256(...).hexdigest().upper()`、`.lower()` で HF LFS 形式と一致                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| PIL decompression bomb 閾値（**訂正**） | Pillow 13.0.0 一次実測: `MAX_IMAGE_PIXELS = 89,478,485`（≈89.5 Mpx）・`_decompression_bomb_check` は > 89.5 Mpx で Warning・> 178,956,970 px（≈179 Mpx）で Error。**§12.2 の「~178/~357 Mpx」は両閾値を 2 倍していた**（履歴記録の改変として明示訂正）。**同型の誤りが並行セッションの記録にも残った**ため `py/utils.py` の per-frame BUG FIX コメントも実測値へ訂正（相手の結論は不変）。still 脚の最悪 RGBA 物化は 0.67 GiB = 1 GiB 予算の内側                                                                                                                                                                                                 |
| 出荷バイナリ完全性                      | `native/bin` 10 本を `stat` 実測: 合計 **43,777,608 B（41.7496 MiB）**。`native.yml`/`native/bin/README.md` の「CURRENT REALITY 43,766,408 B」は**main tip `c38acc9` 出典の日付付き実測**で本文自身が「再ビルド毎に数 kB 動く」と明記 → 出典記録として正しいため不変（更新は zizmor 行スコープ ignore **13 本**（全て native.yml 専用と実測）の再ポイントを要求しコスト対効果で不採用）                                                                                                                                                                                                                                                          |
| **GitHub Actions**                      | **`ci.yml` へ `verify-no-native` を 1 件追加**（§18.5-2 の実測済み盲目点・ファイル末尾 append なので既存行は動かず zizmor ignore 再ポイント不要）。トリガー実測: `ci`/`native`/`security` が `push: branches: [main, dev]` + `pull_request` で dev push を自動受信 → 新ジョブも自動実行。**action ピン 11 本を GitHub API で SHA↔タグ照合 → 11/11 一致**（annotated tag は peel）。**zizmor 1.31.1 `--offline .github` → No findings（16 ignored / **52 suppressed**）**（baseline 51 → +1 は新ジョブの `info[anonymous-definition]`、`--pedantic` の kind 内訳で同クラスと実測）・**actionlint 1.7.7 → 既知の runner-label 5 件のみ（新規 0）** |
| GitHub Actions 実走                     | 結果確認は**次ターン**（ユーザー指示どおり）                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
