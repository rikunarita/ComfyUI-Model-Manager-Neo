# 開発メモ — ComfyUI‑Model‑Manager‑Neo

> **この文書の目的と位置づけ。** 本ファイルは本リポジトリの開発記録です。
> 2026 年 9 月から 10 月にかけて策定・完了した 3 つの計画
> （初版・rust‑lld/PGO・abi3t の計画）で何を実施し、何が達成されたかを一望
> できるように要約し、あわせて今後の開発に必要な恒久規程・技術知見・
> 残件の最終状態を収録します。計測証跡の一次ソースは
> [`../docs/BENCH.md`](../docs/BENCH.md)、開発環境の実測一次ソースは
> [`environment-report.md`](environment-report.md) です。
>
> **計画文書の保存場所。** 2026 年中に用いていた実装計画群は全実装要件の
> 完了に伴いツリーから削除されました。原文は git 履歴に完全な形で保存されており、
> `git log --all -- "Agent/Plan*.md"` の各コミットから復元できます。本メモ内の
> 「付録 C」「§2.2」等の節参照は、それら履歴文書の節を指します。
>
> **現行の作業規程文書（2026‑11‑05 作成）。** 完了済み計画とは別に、これからの
> 実装を進めやすくするための living document として
> [`Plan.md`](Plan.md)（cargo 使用最適化・`tests/` 管理・文書体系）を
> 新設しました。恒久規程の正は本メモ §1.2 で、両者は同一コミットで
> 同期します。
>
> **旧記録の参照について。** コード・CI・文書中の「第 N セッション」
> 「MEMO 2026‑XX‑XX」という参照は、git 履歴に保存されている旧開発メモ
> （30 セッション分の逐語記録 — `git show 88b5e9c:Agent/MEMO.md`）を指します。
> 本ファイルはその全面改写版です。

---

## 1. 恒久規程とユーザ決定

### 1.1 ユーザ決定（現在も有効）

- **リリース公開はユーザ専任**: GitHub Release の作成・タグの publish・
  registry への公開・`main` へのマージ PR はユーザが実施します。セッションが
  担うのはバージョン同期コミットと公開前検証（プリビルト配布 スモーク）までです。
- **圧縮率は速度より優先**: bf16 で 67 % を下回らないという要件に対し、
  C 実装との出力バイト同一による構造的保証で回答しました
  （bf16 実測 0.6623 — BENCH §6.3）。
- **`unsafe` は可能な限り用いない**: フォーマットコアは `unsafe` ゼロで
  目標を達成しました（唯一の例外は安全性レビュー済みの読み取り専用 mmap
  境界 — native/README 参照）。
- **上流 zipnn への issue は起票しない**: C コアのメモリ安全欠陥は Neo 実装内で
  完全に修正し、回帰テストで固定することで担保します（証跡は BENCH §6.4）。
- **バイナリサイズは目安で管理**: 1 本 ≤5 MB（fat binary は per-slice ≤5 MB・
  ファイル ≤10 MB）、10 本合計 ≤40 MB（合計 40 MB 目安 — 超過は warning のみで
  run はブロックしません）。CI のサイズゲートは早期警戒装置として維持し、
  目安超過時はユーザ判断で上限を改定する運用です。現行 10 本は約 43.8 MB で
  目安を約 4 % 超過（1 本あたりのハード上限は全て緑）。
- **HTTP 層は Rust 化しない**: reqwest / axum / utoipa は不採用
  （実測根拠は §4.3）。
- **extended-notify は導入しない**: notify + debouncer-full を直接採用
  （根拠は §4.3）。
- **ユーザ環境でのネイティブコア自動ビルドは行わない**: 「セットアップ時に
  コンパイラもネットワークも要求しない」という配布方針を貫き、非対応
  プラットフォームでは理由を明示してデグレードします。手動ビルド手順は
  native/README.md に文書化済みです（配布計画 §5 に回答記録）。
- **`demo-assets/` はユーザ管理領域**: セッションは変更しません。
- **CI 実行結果の確認**: ユーザが指示したときにセッションが実施します。
- **フォルダアイコンはスパークル無し**（2026-10-05・実機 QA 決定）: アイコン
  刷新と同時に導入したスパークル版ホバーアートワークは「UI 品質を損ねる」の
  実機指摘を受け同日撤去。ホバー表現は CSS フロートのみとします。

### 1.2 開発ワークフロー規程

- **cargo 使用方針**: `check` を常用し、`test` は必要なときだけ（`-p` /
  テスト名フィルタで絞る）、clippy / rustfmt を品質向上に活用し、`build` は
  最終確認のみにします。具体コマンド・push 前チェックリスト・環境固有の注意は
  [`Plan.md`](Plan.md) §1 を正とします（2026-11-05 に文書化）。
- **Rust テスト配置**: 単体 = インライン `#[cfg(test)]`（private 到達可）、
  統合 = `native/crates/znn-codec/tests/`（公開 API のみ）、敵対的 = `fuzz/`。
  差分テストハーネス（旧 `scripts/diff` 系）は プリビルト配布 で退役し、公式相互運用ゲートのクロス検証が
  恒久ゲートです。
- **push 前検証は「native 成果物あり」と「なし」の両方で pytest を実行**:
  ci.yml = なし、native.yml = あり。「なし」の再現は
  `mv native/native-bin/<tag>/mm_core.abi3.so /tmp/`。
- **native.yml で pytest を実行する複数ジョブの pip 依存行は同一内容に保つ**:
  削除も同規程で、「削除 → 当該 CI セルでの実行成功確認」までを 1 単位とし、
  テスト側にも明示的な `importorskip` ガードを置きます。実行時の深い所で
  走る推移的 import は、tests の直接 import を grep しても見つかりません
  （前例: safetensors.torch の save_file 経路が numpy を要求）。
- **`api_version` の bump は 4 者同期**: `py/native.py` の `[N, N]` /
  mm-core `lib.rs` の定数 + テスト / native.yml の abi3-import アサート /
  pytest のアサート。
- **ベンチ証跡 JSON（`scripts/bench/results/`）は再生成しない**: BENCH 本文が
  参照機の実測値を逐語引用しています。ゲート追加時は決定的な欄のみ
  外科的に追記します（前例: `front_render.json` の `rowsParity` /
  `tensorTreeRowsIdentical`）。
- **テストは mutation testing で捕捉力まで証明する**: 対応する回帰を
  意図的に混ぜて失敗、復元して成功、までを確認します。両端が個別に
  テスト済みでも接続部が無テストの「接合部」型ギャップが繰り返しの
  発生源です（§4.5）。
- **fallow（dead-code + dupes）は CI ゲート**: push 前に
  `pnpm fallow:dead` + `pnpm fallow:dupes`。export を削除するときは
  戻り型・注釈型も併せて private 化すると clean です
  （型を残すと連鎖で unused-types 警告に落ちます）。
- **fuzz-long の再ディスパッチはファズ表面が変わったときだけ**: 表面不変なら
  既存 run の証跡と週次スケジュール（日曜 18:00 UTC・7 ターゲット）が
  担保します。PAT からの `workflow_dispatch` はかつて 403（Actions 権限不足）
  だったが、2026-10-07 に当日発行 PAT からの dev への dispatch（hours=1・
  run 37572923805）が成功（204）= 成否はトークンの Actions 権限次第。
  成功すればセッション自身がディスパッチして CI 検証まで完結でき、403 の
  場合は従来どおり GitHub UI からユーザへ依頼します。
- **GitHub Actions の更新は 1 action ずつ別コミット**（bisect 可能にするため）。
- **コミット前に必ず `pnpm build` を実行する**: `pnpm dev` は
  `web/manager-dev.js` を書き出す前に **`web/` ディレクトリ全体を削除する**
  （`vite.config.ts` の `dev()` プラグイン）。コミット済みの本番バンドル
  （`web/manager.js` / `web/style-*.css`）がワークツリーから消え、
  `git status` に削除として出るため、その状態でコミットすると UI が
  読み込めない拡張機能を出荷することになります。`web/manager.js` が
  欠けたツリーは絶対にコミットしません。
- **コミットは日本語の conventional commits**（`type(scope): 概要` + 詳細本文）。
  pre-commit フック = lint-staged + `pnpm typecheck`。環境リセットで pnpm shim が
  消えた場合は `corepack enable --install-directory /usr/local/bin`
  （さもないとフックが `pnpm: not found` でコミットを落とします）。
- **`core` ダンプをコミットに含めない**（.gitignore 対象外のため
  `git status` で確認）。`native-bin/` の `.so` / `.pyd` は gitignore 対象
  （main / tag で CI が生成し、publish bot のみが force-add します）。
- **セキュリティゲートの運用（2026-10-07・配布/CI 整備計画文書）**: 5 層体制 =
  CodeQL default setup（Extended・ユーザ設定側）+ security.yml（OSV-Scanner
  PR 差分/定期フル・zizmor GHAS モード・gitleaks）。ignore/accept は必ず
  **理由付き設定ファイル**（osv-scanner.toml ×2 / .github/zizmor.yml /
  .gitleaks.toml）に記録し、無記録の抑止を禁止する。zizmor.yml の
  cache-poisoning 行単位 ignore は**意図的に壊れやすい**（行ずれで検出が
  復活 = 再レビュー強制のフェイルセーフ）。新規ゲートは導入時に必ず
  発火テスト（混ぜて失敗・復元して成功）で捕捉力を証明する。
- **dev→main マージの uv.lock 競合解決規程（2026-10-20 前例 = PR #84）**:
  Dependabot の security update PR は main へ直接マージされる（仕様）ため、
  次の dev→main マージで uv.lock が競合し得る（双方が base から同一
  パッケージブロックを変更）。解決は**必ず main 側で dev を採用する
  マージを手動構築して push する**:
  `git checkout -b <tmp> origin/main && git merge origin/dev` →
  `git checkout --theirs uv.lock && git add uv.lock` → 検証 4 点
  （① マージ後 uv.lock が dev と byte 同一、② `uv lock --check` 整合、
  ③ `git diff origin/main -- native/native-bin` = 0 行〔バイナリは main 側
  の publish 再ビルド版が自動で勝つ — dev は base 以来未変更のため〕、
  ④ version triple 同期）→ `Merge pull request #N from rikunarita/dev`
  形式のメッセージでコミット（GitHub が PR を merged 扱いにする）→
  `git push origin HEAD:main`。**main→dev の逆方向マージは絶対に禁止**
  （publish bot のバイナリが dev へ混入し、以降の全 dev→main でバイナリ
  衝突と旧版逆流を招く）。競合が uv.lock 以外に広がっていないことは
  マージ前の dry-run（`git merge --no-commit --no-ff`）で確認する。
  前提検証: main 側 merge-base 以降の uv.lock 変更が当該パッケージのみ
  であることを diff で確認し、dev 側版数が修正を包含する（≥ fix）ことを
  確かめてから dev 側を採用する。
- **gitleaks 設定は `[extend] useDefault = true` が必須**: カスタム
  .gitleaks.toml は既定ルールセットを**置換**する（allowlist だけ書くと
  検出ルール ゼロ の偽緑 — 2026-10-07 に発火テストで実証・公式 README
  「default rules do not apply」）。allowlist は generic-api-key への
  ルールスコープ `[[rules]]` + `[[rules.allowlists]]`（v8.25+ 様式）。
- **SHA ピンは commit SHA へ解決する**: annotated tag は /git/ref/tags の
  object.sha が **tag object** を指すため /git/tags で dereference 必須
  （rust-cache/pnpm-action-setup で誤ピン前例 — zizmor online の
  ref-version-mismatch が捕捉）。dtolnay/rust-toolchain の @stable/@nightly
  は**ブランチ**（tag 不在）のため ref-pin 方針（zizmor.yml policies +
  uses 行へ監査日と head SHA のコメント併記）。
- **git push が「remote: Internal Server Error」で継続失敗したら
  `git -c http.version=HTTP/1.1 push` を試す**（2026-10-07 実証: API 経由の
  ref 作成は成功する receive-pack 経路固有の障害。GitHub status は
  operational 表示のままだった）。
- **ローカルの キー入力→描画 実行は必ず `--json-out /tmp/...` 付きで**: 引数なしは
  既定出力先が `scripts/bench/results/front_render.json` = **証跡 JSON を
  上書きする**（§1.2 の再生成禁止規程違反。2026-10-07 に違反→即時復元の
  前例）。
- **Actions の run 失敗 ≠ job 失敗**: ジョブが物化されない run 失敗
  （ランナー起動失敗クラス）が存在する（前例: native run 37655092156 =
  14/14 物化ジョブすべて success なのに run failure・abi3-import 4 セル
  不明。次の上位集合 push が 18/18 success で一過性を実証）。判定は
  jobs API の total_count と上位集合 run の結果で行う。
- **lint-staged はステージされた .py へ ruff を実行する**: 意図的に規則
  違反するファイル（発火プローブ等）は `# ruff: noqa` 必須。hook 失敗時の
  「Task killed: prettier --write」表示は**他タスク失敗の巻き添え表示**で
  あることがある（真因は ruff タスクだった前例）。1 GiB 環境では prettier
  タスク自体が kill されることもあり、事前の `pnpm exec prettier --write`
  が回避策。
- **セッション冒頭はリモートの dev tip を確認する**: 外部からの force-push
  巻き戻し（2026-09-26）から 12 コミットの SHA を GitHub API + ローカル
  reflog で回収・マージした復旧前例があります。`.git` 自体を失った場合は
  リモートから再 clone します（push 済みなら無損失）。

## 2. 開発環境（実測）と再構築手順

### 2.1 スペック

2 vCPU（Skylake-SP・AVX-512 あり・**SHA 拡張なし**）/ RAM **1 GiB**（swap なし）/
ディスク ~9.9 GB / Debian 12（ホストカーネル 4.19・Kata VM）/ Python 3.11.2
（`/opt/arena-python`）/ Node v20.20.2 / git 2.39.5。詳細と一次実測は
[`environment-report.md`](environment-report.md) を参照してください。

> **スペックはセッションで変動します**（2026-11-05 実測の追記）: 同年第 2 セッションの
> サンドボックスは **16 vCPU / RAM 64 GiB / Debian 13.6 / Python 3.12.13 /
> Node 22.22.2 / ディスク 429 GB 空き**でした。重い並列ビルド・全テストは
> 大きい側で、`CARGO_BUILD_JOBS=1`・`setsid` 等の小スペック対策（§2.3 /
> [`Plan.md`](Plan.md) §1.4）は 2 vCPU / 1 GiB 側で必要です。

12 GB モデル級の KPI 実測はこの環境では不可能なため、~256 MB 級で実測し、
検証済みの外挿を BENCH に明記する規程です（推測ではなく「実測 + 外挿」）。
絶対値の判定は参照機（8C/16T・NVMe — Plan §2.2）で行います。

### 2.2 再構築チェックリスト（セッション冒頭）

apt / pip / rustup / node_modules はターンをまたいで永続しません
（ワークスペースのファイルは永続します）。

1. `apt-get update && apt-get install -y build-essential libpython3.11-dev curl pkg-config`
   （clang / mold は不要 — リンカーは rust-lld が既定です。2026-10-01、
   rust-lld/PGO 計画文書 工程 1）。
2. rustup（stable）+ `rustup component add rustfmt clippy llvm-tools`。
3. Python 依存: `pip install pytest pytest-asyncio aiohttp markdownify huggingface_hub "hf_xet>=1.5.2,<2.0.0" modelscope_hub pillow numpy safetensors ruff mypy pyyaml`
   - `torch --index-url https://download.pytorch.org/whl/cpu`
     （torch はフルカバレッジ用 — 無いと 11 件が skip）。
4. `corepack enable --install-directory /usr/local/bin` → リポジトリ root で
   `corepack pnpm install --frozen-lockfile`。
5. dependency-cruiser 18 は Node ≥22 が必須（常設は 20.20.2）→ 公式 tarball の
   Node 22 を /tmp へ展開し `node_modules/.bin/depcruise src`。
6. テスト用 native `.so`: `cd native && CARGO_BUILD_JOBS=1 cargo build -p mm-core`
   → `cp target/debug/libmm_core.so native-bin/linux-x86_64/mm_core.abi3.so`。
   debug ビルドで十分です（api_version ハンドシェーク・全 pytest・bench
   cross-check が release と同一結果）。
7. 手順 3–4 は `uv sync --frozen` 一発で代替可能（pyproject の
   `[dependency-groups] dev` + uv.lock が dev/test/build 依存 + torch CPU を
   再現 → `.venv/bin/python -m pytest tests`）。pip 手動インストールは
   uv が無い場合のフォールバックです。

### 2.3 環境の癖

過去セッションで遭遇した落とし穴と回避策の実地メモ（rustup-init の直接取得、
cc 不在時の ziglang による cc / llvm-ar shim、release LTO ビルドのメモリ逼迫、
apt スループットの劣化、pnpm サプライチェーン検証の OOM、uv `--system` の
対象解釈、bash ツールの変数展開とバックグラウンドプロセスの寿命など）は
[`environment-report.md`](environment-report.md) §11 に集約しました。

## 3. 計測方法論

ベンチスクリプト・テスト・BENCH が「MEMO §3」「MEMO 2026-09-23」として
参照する定義です。

- **ゲートプロトコル**: A/B の両側（旧実装 vs 新実装、baseline vs PGO など）を
  **同一セッションで交互計測**（3 ラウンド以上）、**steal ゲート**（共有
  2 vCPU ホストの他プロセスに汚染されたラウンドを破棄して再計測）、
  **サブプロセス分離**、2 連続 PASS を要求します。ゲートなしの計測は
  同一設定でも 2–3 倍揺れます。
- **判定 = 側別中央値比**: min-of-N 判定は共有ランナーで外れ値ラウンド同士の
  組み合わせによるアーティファクトを 2 run 連続で生んだため採用しません
  （min / best は参考並記、退行監視は中央値 < 0.95）。steal ゲートは
  バースト的な割当・スケジュール干渉を捕捉できない（/proc/stat の steal に
  現れない）ため、判別手段は安定対照（hash ±0.4 %）とラウンド別表のみです。
  実装 = `scripts/pgo/train.py::summarize_workloads()`（BENCH §13.6）。
- **ラウンド別の生サンプル**（`roundsA` / `roundsB`）を JSON と job summary の
  両方へ記録し、解釈は必ずラウンド別表で行います（N=5）。round 0 は両側とも
  冷間（ページイン・周波数）、15–95 ms 級の微小窓は同一バイナリでも
  側内変動 2.1 倍に達します。
- **共有ランナーの絶対値はゲートにしない**: キー入力→描画 bench
  （`scripts/bench/front/render-bench.mjs`）のゲートはすべて同一実行内比率です。
  絶対値は env ブロック付きで記録し、判定は参照機（Plan §2.2）で行います。
- sha2 0.11 の SHA-256 に **AVX2 バックエンドはありません**（SHA-NI か
  ソフトウェア実装のみ。`x86-avx2` は SHA-512 専用）→ SHA-NI 非搭載機では
  検証ハッシュ ~156 MB/s が e2e の壁になります（内訳は BENCH §7.1）。

## 4. 技術知見・教訓

### 4.1 ビルド / ツールチェーン / CI

- **prettier は完全な依存ツリーで実行する**: prettier-plugin-tailwindcss の
  クラス順は tailwindcss 本体 + `tailwindStylesheet`（src/style.css）の解決に
  依存します → `pnpm install --frozen-lockfile` 後の `pnpm format:check` が
  唯一の正です。
- **GH Windows ランナーは `core.autocrlf=true` でチェックアウトする**:
  rustfmt.toml の `newline_style = "Unix"` は全 .rs の fmt ゲートを破壊します →
  既定（Auto）+ `.gitattributes: *.rs text eol=lf` が正解。
- **maturin の universal2 ターゲット名は `universal2-apple-darwin`**。
  macOS の setup-python（python.org ビルド）はリンク可能な libpython を
  持ちません（フレームワークのみ）→ `cargo test -p mm-core
--no-default-features` は macOS 除外（clippy `--all-targets` +
  ビルド & import 疎通で担保）。
- **Linux から Apple ターゲットへのクロスは PyO3 0.29 で不可**（実測）:
  rustc/pyo3 の `-Wl,-exported_symbols_list`（2 引数形）と
  `-undefined dynamic_lookup` を zig cc が誤変換します（zig 0.15.2 / 0.16.0
  双方）→ macOS ホストビルド + lipo が正経路。
- cargo-zigbuild + zig 0.16 の `ignoring deprecated linker optimization
setting '1'` 警告は無害です（成果物の glibc ≤2.28 は readelf で確認済み）。
  zigbuild のリンクは `CARGO_TARGET_*_LINKER`（zig 由来の wrapper）が
  `.cargo/config.toml` の設定より優先されます。
- **PyO3 0.29**: 宣言的 `#[pymodule] mod` 構文が正（関数形は deprecated）。
  `use pyo3::prelude::*;` は mod の内側にも必要。**GIL 解放の API 名は
  `py.detach()`**（`allow_threads` ではありません）。`PyErr` は `Ungil` なので
  `PyResult<T>` で返却可能。クロージャへ `&str` 借用は持ち込めないため
  owned 化します。
- **jiter 0.17**: オブジェクト反復は `next_object()` で開始し、後続キーは
  `next_key()`（next_object の反復継続は ExpectedSomeValue）。
- **bincode**: crates.io の `max_stable_version = 3.0.0` は名前占拠を防ぐための
  `compile_error!` プレースホルダです → **2.0.1 が真の安定版**。
- **macos-universal2 は fat binary**: サイズ予算は per-arch スライス判定
  （各 ≤5 MB）+ fat ファイルは 2 倍予算。CI の size-budget は
  **FAT_MAGIC の content 判定**（path 非依存 = download-artifact の LCA で
  ディレクトリ断片が消えても堅牢）。
- **huggingface_hub 2.0 は `HfApi.list_models(sort=)` の注解を閉じた Literal に
  狭窄します** → `cast(Any, sort)` パターン（`# type: ignore` は
  warn_unused_ignores 環境と hub 未導入環境の双方で壊れるため不採用）。
- **テストは POSIX のエラー文言に依存しない**（`io_ctx` が全プラットフォームで
  「操作 + パス」を付与する形に強化済み）。Windows の報告パスは
  `utils.join_path` で統一し、テストは normalize して比較します。
- CI が書く JSON 証跡は `json.dump(indent=2)` + 末尾改行（prettier ゲート）。
- **pnpm 10+ は `.npmrc` から auth / registry 設定しか読みません**:
  `minimumReleaseAge` 等のサプライチェーン設定は `pnpm-workspace.yaml`
  （camelCase キー）が正です。既定ゲート下では `pnpm update` / `install` の
  検証ステップが 1 GiB 環境で OOM します（回避策は environment-report.md
  §11.3）。当日公開版はゲートが拒否するため、1 日以上経過した版へ pin します。
- **uv**: `uv pip install --system` はアクティブな venv が無いとき PATH 先頭の
  非 venv Python を対象にします（このサンドボックスでは
  `--break-system-packages` が必要。GitHub ランナーの setup-python には
  `--system` がそのまま刺さります）。torch CPU は `[[tool.uv.index]] explicit` +
  `[tool.uv.sources]` で CPU wheelhouse へ。root pyproject は
  `[build-system]` 無し = `[tool.uv] package = false` で仮想プロジェクト化。
- **zenwebp 0.4.4**（純 Rust WebP codec・`forbid(unsafe_code)`・AGPL-3.0）:
  エンコードは `EncodeRequest::{lossy, lossless, new}`、静止デコードは
  `oneshot::decode_rgba`（常に RGBA）、アニメは
  `mux::{AnimationEncoder, AnimationDecoder}`。**`AnimationDecoder` のフレームは
  has_alpha により RGBA(4 B)/RGB(3 B) が変わる**ため、
  `znn_codec::webp::decode_animation` は長さで判別し RGBA へ正規化します。
  **PIL は WebP のフレーム毎 duration を公開しない**（GIF は公開）→
  アニメ WebP 入力は native デコードで duration を保持。canvas 次元は
  `ImageInfo::from_webp` でデコード前にガードします（敵対的ヘッダの
  過剰確保防止 = ファズの要点）。
- **GH ランナーの apt ハングは実在します**（native run #80: apt ステップが
  無出力で 6 時間ハングし run 全体が cancelled。同一ステップは前後の run では
  20 秒未満 = ミラー側の一過性ストール）→ 全 apt ステップへ
  `timeout-minutes: 10`、全ジョブへ `timeout-minutes: 60`。
- **maturin `--pgo`（1.15.0）の実装事実**: `pgo-command` は project_root
  （= native/）を cwd にシステムシェル経由（unix `sh -c` / Windows `cmd /C`）で
  実行され、PATH 先頭に一時 venv の bin、`LLVM_PROFILE_FILE` は maturin が設定。
  `llvm-profdata` は rustc sysroot → PATH の順で解決されるため
  **`llvm-tools-preview` component が必須**です。profraw がゼロなら明示的に
  bail します。`pgo-command = "python ../scripts/pgo/train.py"` の相対パスは
  cwd=native/ で正しく、これが train.py を標準ライブラリ専用に設計した
  理由です（requires_dist が空のため venv に何も入りません）。
- **計装 universal2（fat）dylib は macOS でインタプリタ終了時に SIGSEGV**:
  トレーニング自体は完走しますが、終了時のプロファイルランタイム flush で
  クラッシュし profraw が出ません（単一 arch の PE / ELF では再現せず）→
  **macOS は非 PGO 出荷**。macOS ホスト無しではデバッグ不能なため
  推測修正は禁止（再評価は upstream 修正後に arm64 単一 arch から）。
- **PGO × fat LTO の warn-missing-function は良性乖離が支配的**（実測 13.81 %:
  ジェネリック実体化・クロージャ実体・計装時に完全インラインされた関数の
  アウトオブライン復元）→ profile-check ゲートはしきい値 50 % + 陽性プローブ
  （Total count）。**しきい値を dev（非 LTO）実験で較正してはいけません**
  （乖離が 0.055 % まで縮むためゲートが厳しすぎる側で壊れます）。判定器は
  `scripts/pgo/profile_check.py` に恒久化（mutation 5 変種で検出力を実証）。
  プロファイルの形状（関数集合と missing 比率）はシード固定により
  決定的に再現し、Total count は ±0.1 % のランナー変動がある（rayon の
  並列分割順）ため count 条件は `> 0` のみです。
- **cargo-zigbuild の zig 探索順**: ① `CARGO_ZIGBUILD_ZIG_COMMAND`
  （非空かつ**パス実在が必須**）→ ② `python3 -m ziglang` → ③ PATH の `zig`。
  ziglang wheel の console script は `python-zig` のみで ③ は永久に不発、
  ジョブ中段の setup-python 切替で ② も壊れます → **恒久対策はツールチェイン
  導入時に site-packages 内実体の絶対パスを解決し
  `CARGO_ZIGBUILD_ZIG_COMMAND` を `$GITHUB_ENV` へ pin すること**
  （生成される linker wrapper が同変数を自分で再エクスポートするため、
  1 回の pin でジョブ全体に伝播します）。
- **pyo3 0.29.2 の abi3-pyXY feature は上向きチェーン**
  （`abi3-py312` ⇒ py313 ⇒ py314 ⇒ py315 ⇒ 素の `abi3`）→ floor の実体は
  「有効化された最小の pyXY」（pyo3-build-config `get_abi3_version()` の
  昇順スキャン）。floor のアサートは「最小有効 minor == N」の形で書きます
  （「より高い abi3-pyXXX が居ないこと」の形は常に誤検出します）。
  `abi3t-py315 = ["abi3t", ffi]`（上向きチェーン無し）。
- **`cargo metadata` に `-p/--package` セレクタは無い** → feature のスコープは
  `package/feature` 修飾名で指定。ゲート helper が `capture_output=True +
check=True` で cargo の stderr を握り潰すと CI ログに traceback しか
  残らないため、非ゼロ時は stderr を写してから exit します。
- **macOS ランナーの /bin/bash は 3.2**: `set -u` 下では空配列が
  ダブルクォート内でも unbound になります → `${arr[*]+"${arr[*]}"}` ガード
  （GNU ソースから自ビルドした 3.2.57 実機で動作確認済み。5.2 でも同一）。
- **GitHub Actions のキャッシュは「ref 単位スコープ × 10 GB/repo」**:
  dev→PR→main の納品形では同一キーが 3 コピー保存され、PR run が作った
  キャッシュは `refs/pull/N/merge` スコープに入り**マージ後はどこからも
  復元できません**（タグ run も同様）→ `Swatinem/rust-cache@v2` の `save-if` を
  main / dev の非 PR イベント限定にしています（7 箇所）。
  **restore-key フォールバックは `last_accessed_at` を更新する**ため、
  復元不能キャッシュが LRU eviction を生き残り、代わりに live なブランチ
  キャッシュが削除されます → 能動的な削除が必須です:
  `cache-cleanup.yml` + `scripts/actions_cache_sweep.py`
  （PR クローズ時に当該スコープ、週次日曜 03:40 UTC + dispatch で
  pull・tags・世代落ち。削除は非破壊 — 最悪でも cold build が 1 回）。
  上限の引き上げは支払方法の登録なしでは HTTP 402 で不可。rust-cache の
  キー末尾ハッシュは全 Cargo.toml / Cargo.lock 等が対象のため、依存を触る
  たびに旧世代が残ります（`--older-than-days` の名前ベース削除で一括整理）。
- **runner は `GITHUB_TOKEN` を step の環境変数に自動注入しません**
  （トークンは `secrets.GITHUB_TOKEN` / `github.token` の式コンテキストから
  のみ供給）→ REST を叩く step は必ず
  `env: GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}` を明示します。
- **`upload-artifact` の既定保持は 90 日** → 検証用の `native-bin-*` は
  `retention-days: 7`（fuzz-crashes / pgo-measure-report は証拠物件のため
  据え置き）。

### 4.2 フロントエンド / V8

- **比較キー化 comparator（bench ゲートで機械固定）**: V8 は**既定 options の
  `localeCompare`** に内部キャッシュ済み既定 collator の高速経路を持ち、
  hoisted `Intl.Collator` より ×2.1–3.5 速い → 既定 variant は `localeCompare`
  を維持。**options 付き**に高速経路は無く、`{numeric:true}` は hoisted
  numeric Collator が ×23–33 速い → numeric variant のみ Collator 化。
  この設計判断は CI の V8 でも再現しており、Node 更新時に再検証します
  （Node 26 の運用規程）。
- **shallowRef 移行の手順**: 全消費者の影響棚卸しを先行（doc コメントに
  列挙）→ 読み取り専用または cloneDeep 後操作のみであることを確認 →
  イミュータブル差し替え（`models.value = {...models.value, [folder]: resData}`）。
  getter watch（`() => modelsData.value[type]`）は ref 自体を追跡するため、
  shallowRef でも再代入で発火します。
- **巨大 payload の cloneDeep は隠れコスト**: 65,268 テンソルで 218.5 ms、
  87,195 ノードの tree で 130.0 ms がダイアログを開くたびに発生していました →
  読み取り専用表示 payload は**参照共有**（保存経路がこれらを送らないことで
  安全）+ snapshot 除外 + `toRaw()` 経由の読み取り（Proxy トラップ回避）。
  端到端 ≈1,589 → ≈13 ms（BENCH §11.3.1）。
- **テンソルツリー**: Rust pre-order 線形符号 + JS 遅延インデックス
  （87k ノードを materialize しません）。**描画行の順序は
  `tensorTreeRowsIdentical` ゲート**が legacy fold と機械照合します
  （collapsed + 全展開 152,462 行）。
- フォルダアイコンの `<img>` は 2026-10-05 の刷新で静的 SVG になったため
  `decoding="async"` を適用済み。旧規程「SMIL アニメーションの `<img>` に
  decoding=async は意図的に非適用（タイムライン再開挙動が変わる）」は SMIL
  退役とともに過去のもの。`loading="lazy"` は仮想スクロール済みのため不導入。
- **v-html 注入の生 svg は `size-*` クラスを必ず付ける**（2026-10-06 実機バグ）:
  `Button.vue` 基底の `[&_svg:not([class*='size-'])]:size-4` フォールバックが
  クラス無し svg を 16px へ縮め、ラッパー側の `[&>svg]:size-5`（特異度 0,1,1）は
  同フールバック（0,2,1）に負ける。Lucide 兄弟アイコンは明示 `size-*` を持つため
  `:not(...)` で除外され 20px のまま → 同一行で HashReverse アイコンだけ小さく
  見える原因になった。対策は svg ルートへ `size-5` クラスを注入して
  フォールバック対象から外すこと（`HashReverseIcon.vue`）。
- `scripts/bench/front/render-bench.mjs` は `--cross-check` 無しなら native 不要・約 30 秒
  （縮小パラメータで約 6 秒）。pnpm ストア外の tsc は `MMNEO_TSC` で渡します。

### 4.3 バックエンド（Python / native 接続）

- **HTTP を Rust 化しない実測根拠**（Plan §3.8 / BENCH §11.4 の一次記録）:
  reqwest 0.13 は feature 名変更（`rustls-tls` → `rustls`）で aws-lc-sys
  （C/asm・cmake 必須）+ ring を引き込み、「コンパイラ不要」の配布哲学と
  衝突します。最小プローブ cdylib は実測 **~4.9 MB**（HTTP スタックだけで
  サイズ予算の ~1.9 倍超過）・依存 167 crates。native-tls は OpenSSL 動的リンクで
  zigbuild の glibc 2.28 床を破壊。huggingface_hub 2.0 は httpx 基盤のため、
  Rust 化は「統一」ではなく**第 3 のスタック追加**になります。重い HF 転送は
  hf_xet で既に Rust 化済み。axum（サーバ FW）/ utoipa は aiohttp
  PromptServer 登録モデルに非該当。
- **extended-notify 不採用の実測根拠**（Plan §3.1 の一次記録）: 単一作者・
  ダウンロード数が本体ライブラリと 3 桁以上差・debouncer-full の旧版ピン
  （^0.6）・tokio の出荷バイナリ混入。目玉機能（root 再アーム・kind フィルタ・
  ポーリング）は Neo 側で数行で代替可能で、ポーリングは notify 本体の
  PollWatcher に標準搭載。本当に必要なのはグルー（inotify 予算管理・
  network FS 検出・path→type・既定 OFF）= `py/watcher.py` に実装済み。
- **aiohttp parity の契約**（`py/http_client.py`）: requests の timeout
  `(connect, read-between-bytes)` → `ClientTimeout(connect=…, sock_read=…,
total=None)`（**total ではない** — 120 ms 間隔 2 チャンクのストリーミングで
  実測固定）。`HttpStatusError` は `raise_for_status` の文言を**逐語再現** +
  `.response.status_code` を維持（Civitai の 401 誘導文が依存）。JSON は
  **content-type を検査しない**（`content_type=None` — ModelScope CDN が
  octet-stream で返す実例）。宣言 charset を尊重し、未知 codec は UTF-8 へ
  degrade（LookupError 捕捉）。`trust_env=True`（プロキシ環境変数）。
  共有セッションは**イベントループの変化を検出して再作成**
  （None→生成は await を挟まない同期アトミック = 並発初回呼び出しでも安全）。
- **`requests` は modelscope_hub の推移的依存として残ります**
  （`Required-by: modelscope-hub` を実測）— Neo の直接使用ゼロ化後も環境に
  存在します（直接使用ゼロは AST テストで固定）。HTTP クライアント統一の利点は依存削減ではなく
  構造です（IO プール専有の解消・方針の一元化・テスト可能性）。
- **IO プール枯渇クラス**: 8 本の io ワーカー上でのブロッキング HTTP は、
  遅い CDN で read timeout（最大 120 秒）分スロットを専有し、scan / hygiene /
  preview が連鎖的に遅れます。ネットワーク待ちはイベントループ、executor には
  CPU 段のみ（同クラス: model-info ルートの executor 化、watcher arm/release の
  executor 化、resume seeding の executor 化）。
- **GIL 規律**: 長時間・ブロッキングの native API は `py.detach()` で解放します
  （違反の前例: walk_models / move_with_sidecars —
  `test_walk_models_releases_the_gil` で機械固定）。**watcher の arm/release は
  executor 経由、poll はループ上**（mutex swap + 小 JSON = 安い、が設計意図）。
  Python 側の重い段（hash / PIL / ヘッダ解析）は executor。
- **native 化は自動では速くなりません**: `parse_header_json` の重複テンソル名
  検査が線形走査（O(n²)）だったため、64,491 テンソルの MoE で native が
  **×18 の退行**（6,098 ms vs legacy 334 ms）→ `HashMap<name, pos>` O(1)
  last-wins へ修正し 212 ms（legacy 比 ×1.58 速）。compress も共有経路のため
  6 秒 → 数十ミリ秒。**実規模での端到端計測が必須**です。
- **ヘッダ解析は 1 ルート**: `get_model_header` が metadata + tensors + tree を
  一度に返し、`(mtime_ns, size)` スタンプガードを掛けます（2 回の native 呼び出し
  の間にファイルが差し替わると tree を落とす — フロントの leaf 数検査
  `leaves.length === tensors.length` と二重）。
- **watcher の設計定数**（テストから monkeypatch 可能な module 定数）:
  `SETTING_TTL=5.0` / `TYPE_COOLDOWN=2.0` / `DEGRADE_RETRY=600` /
  `MOUNTINFO_TTL=60`。rescan / type のクールダウンは**消費されたシグナルを
  意図的に間引きます**（30 秒 TTL が correctness の床）。シングルトン
  `watcher.watcher` とクラス `ModelWatcher` は分離済み。
- **request 無しでの設定読み取り**: ComfyUI の `get_request_user_id` は
  single-user で request に触れない（app/user_manager.py を一次確認）→
  background task は `request=None` で読めます。`--multi-user` では例外 →
  既定値（OFF）へ degrade = 安全側。
- **設定 ID 文字列は ComfyUI が永続化するキーのため改名禁止**
  （`ModelManager.Scan.*` 系 — 改名は既存インストールの保存値を孤立させます）。
  歴史的な ID の吸収は `resolve_setting_key`。
- **既知の非バグ事項**: `decompressedTensors` は native = 実デコード数 /
  legacy = infos エントリ数（ゴースト infos を持つ壊れファイルでのみ差）。
  legacy の「dst 存在チェック後の競合」は native の create_new で構造的に
  解消済み。サーバ kill 中のジョブスレッドは道連れで終了します
  （残った tmp は起動時クリーンアップの 15 分規則が回収。コミット済み成果物は
  rename の原子性により不整合になりません）。
- **アップロード preflight ハッシュ**: `upload_hf.py` の `hash_local_file` は
  Python hashlib の 1 MiB ループで io_executor 上で走っていました
  （CPU 作業 — プール意味論的にも cpu 側が正）。hashlib も OpenSSL 経由で
  SHA 拡張を使うため純速度差は小さく（BENCH §10.2）、実益はループ除去・
  経路統一・GIL 解放です。
- **`EXTENSION_SUFFIXES` の flavour 行列**（CPython 一次ソースで確定 —
  `Python/dynload_shlib.c` / `dynload_win.c` / `_bootstrap_external.py`）:
  POSIX では **`.abi3*` 項が `#ifndef Py_GIL_DISABLED` の内側、`.abi3t*` 項は
  無条件**。`FileFinder._find_spec` は `name + suffix` しか照合しないため、
  free-threaded 3.15 では `mm_core.abi3.so` をどの名でも解決できず
  `ModuleNotFoundError` になります。**`Py_GIL_DISABLED` ガードは 3.15 で
  導入された**ため、3.13t / 3.14t は `.abi3.so` を**受理してしまいます**
  （dlopen まで届く）= ローダーが ft < 3.15 を早期拒否する根拠は
  「解決できないから」ではなく「解決できてしまうから危ない」。
  GIL 3.15 は両 family を併記します（abi3-import の「3.15 GIL × abi3t」セルは
  成立）。**Windows には family 差がファイル名に存在しません**（`.pyd` 2 項のみ）
  → flavour 分離はディレクトリ名（`<tag>` vs `<tag>t`）だけが担い、
  ABI タグ付きファイル名を前提にできるのは POSIX のみです。

### 4.4 ファジング

- **blob_decompress の OOM（fuzz-long run 1・2）の根因はコード欠陥では
  ありません**: ハーネスの threads=1 が default_threads() と異なるため
  `with_threads` が exec 毎に新規 rayon プールを生成・破棄し
  （OS スレッドの churn → サニタイザメタデータが ~35 B/exec で累積）、
  rss_limit に到達していました → 明示スレッド数のプールをキャッシュ +
  上限ガードで解消（定常窓 ~44 → ~9 B/exec。再ディスパッチ run は
  1.9 億 execs / 3 h 完走・peak RSS 164 MB・クラッシュ 0）。副次対策:
  出力バッファの thread_local grow-only 化、
  `ASAN_OPTIONS=quarantine_size_mb=32:release_to_os_interval_ms=200`
  （cargo-fuzz は自前変数を**追記**するため環境変数は子へ到達します）、
  `rss_limit_mb` 4096。OOM 入力（88 B）は corpus へ回帰シード化済み。
- **libFuzzer の OOM レポートは stderr のみで `crash-*` アーティファクトを
  残しません** → アーティファクト 0 件でもジョブログを読みます。
- **現行ターゲットは 7 種**: `huf_decompress` / `zn_header` /
  `codec_decompress` / `st_parse` / `blob_decompress`（キャップ 1 MiB で駆動）/
  `delta_decompress` / `webp_decode`。native.yml の fuzz-smoke ループと
  fuzz-long.yml の matrix は**同一コミットで**拡張します。
- 18 時間の完走証跡は codec 無変更の間有効です。再ディスパッチはファズ表面が
  変わったときのみ（§1.2）。

### 4.5 テスト規律

- **ゴールデン parity 規程**: 同一 fixture を native と Python 経路の双方で
  実行し（エンジン切替は旧 `MM_NATIVE` 環境変数から `core_if_enabled` 注入へ
  移行済み）、`native == legacy` を完全構造比較します
  （scan / hygiene / header / hash / walk / move / batch）。byte-exact 復元は
  sha256 で検証。
- **MockHub パターン**（`test_http.py`）: 実 aiohttp TestServer +
  `calls` 記録で**往復回数と順序**まで固定します（ライブ API 依存ゼロ・
  録画フィクスチャの陳腐化なし）。
- **fake core 注入パターン**: `monkeypatch.setattr(service, "_core", ...)` /
  `monkeypatch.setattr(download.native, "core_if_enabled", ...)` →
  **native バイナリ無しで** inline-hash / watcher 経路をテスト可能
  （= ci.yml の成果物なし環境でもカバーされます）。
- **`download_model_file_http` を直接駆動するテストは
  `md.get_task_status(task_id).status = "doing"` が必須**（TaskStatus 既定の
  `"pause"` だと書き込みループが協調ポーズで即 break → 0 バイト）。
- watcher テストは必ず**新しい `ModelWatcher` インスタンス**で作ります
  （シングルトンを汚すとクールダウン状態が持ち越されます）。
- executor 配置の検証は**スレッド ident の記録**で決定論的に
  （start/stop は executor、poll はループ上）。
- cancel 伝播の待機は**条件ベース**（`asyncio.wait_for(event.wait(), timeout)`)
  — 固定回数の `sleep(0)` ループは回数依存で理論上 flaky です。
- `stubs.py` は ComfyUI master のセマンティクスをミラーします
  （`safetensors_header` の <8 B ガード差は文書化済み — 呼び出し側の
  `except Exception` が両者を同じ結果へ写像）。`write_safetensors` は
  バイト制御された正準 writer（8 バイト整列・`__metadata__` 先頭・
  insertion / sort 両順）で、torch 往復では書けない「非ソート順ファイルの
  byte-exact 復元」をテスト可能にしています。
- **`time.monotonic()` は uptime 基準 — テストで「十分大きい」を仮定しない**:
  TTL 失効テストでキャッシュ stamp に絶対原点 `0.0` を使うと、起動直後の
  CI ランナー（uptime < TTL 秒）で「まだ失効していない」判定になります
  （実例: `test_mountinfo_body_is_cached_within_the_ttl`）→ 相対原点
  `now - (TTL + 1)` を使います。**本番コードにも同根の欠陥がありました**
  （watcher のクールダウンが「未放送」を monotonic 0.0 の既定値で符号化 →
  起動 60 秒未満のランナーで初回 rescan 放送が抑制された）→ None sentinel 化 +
  固定時計の回帰テストで決定論化。**教訓: monotonic 比較の「無い」状態は
  必ず None / sentinel で表し、数値原点 0.0 を使いません**。
- **mutation 検証は「アサート無しの try/except-pass」も探します**
  （例外を要求しておらず、どんな退化でも成功していた前例 →
  `pytest.raises` 化。同型: loop / アニメ ICC の保持が Python 側で未固定 →
  接合部テストの追加で捕捉を実証）。
- **`sys.version_info` の monkeypatch はサードパーティの import 時分岐に
  漏れます**: バージョンピン（GIL 3.12 偽装）下で aiohttp が初回 import されると
  `client_ws.py` の `>= (3, 13)` 分岐が偽になり `typing_extensions.TypeVar`
  経路へ入り、実際の 3.15 ホストでは以降のテストが連鎖して失敗します
  （**一度壊れると回収不能**）
  （CI が無事だったのは収集順の偶然でした）→ ピンを持つテストモジュールは、
  モジュール import 時（どの fixture より前）に必要なサードパーティを
  `importlib.import_module()` でウォームアップしておきます。
- **実 import 機構に触れるテストは「偽装した解釈系」で走らせてはいけない**
  （ピンが差し替えるのは Python 層の属性だけで、`EXTENSION_SUFFIXES` /
  `FileFinder` / `dlopen` は本物の解釈系のまま）:
  (1) 実ホストの信号で走らせる（`_use_real_interpreter` パターン =
  モジュール import 時に `_REAL_VERSION` / `_REAL_ABIFLAGS` /
  `_REAL_GIL_DISABLED` を退避 → monkeypatch で再設定。undo は逆順のため
  二重 setattr でも元の値へ戻ります）、
  (2) 期待ファイル名をハードコードせず flavour（`is_free_threaded()`）から
  導出する、
  (3) tag が None の skip には `tag_rejection_reason()` を出し
  「成果物不足」と「解釈系非対応」を区別する。
  副次利得: floor 未満ホストでピンが tag を捏造し、実 import が未定義
  シンボルで失敗する潜在の誤検出も同時に消えます。
- **浮動小数点変換の parity は「乖離窓」をピン留めする（単一サンプルでは
  検出不能）**: `ns_to_ms` の旧実装 `(ns as f64)/1e6` は epoch ns > 2^53 で
  f64 変換が 256 ns 量子へ不可逆となり、.5 境界近傍で round_ties_even の
  判定が反転 — CPython の `round(int/int)`（int/int は**正確な商の正しい
  丸め**）と約 1/10,000 のタイムスタンプで 1 ms 乖離した（実測:
  2026-10-07 macOS integration の test_scan_survives_a_non_utf8_sidecar
  1 件失敗・直前 9 run 連続緑・再実行は緑 = 典型 flake 像）。旧単体テストは
  live-stat 1 サンプル＋小さい合成値（<2^53 = 変換が正確な領域）のみで
  構造的に検出不能。修正 = 整数商＋余り（div_euclid/rem_euclid →
  `q + f64(r)/1e6`。|q|<2^53 で q は f64 正確、r/1e6 の内側丸め誤差 ≤2^-54
  は判定中点（奇数×2^-13）へ届かない = 分母 1e6 と 2^13 の共通因子 2^6 では
  奇数分子が相殺しないため。唯一の完全タイ r=500_000 は q+0.5 が f64 正確）
  = **全 i64 で CPython とビット一致することを証明可能**。負 ns は
  div_euclid が Python divmod と同じ floor 意味論で一致。検証 = 実測乖離 ns
  の両方向ベクタ 3 本の回帰ピン（mutation 検証: 旧実装で CI 観測値ちょうど
  で失敗・新実装で成功）＋ CPython との 3M ランダム照合（現代 epoch・負・
  小値・2^53 境界・i64 極値）で乖離ゼロ（旧式 41 件）。**教訓: 丸め・精度の
  parity 契約は、実測された乖離ベクタと両方向をテストに固定する。**

## 5. 完了した計画とその成果（過去に何をしたか）

3 つの計画の全実装要件は 2026-09-23 から 2026-10-03 にかけて完了し、
CI と公開パイプラインが正常に実行されることまで確認済みです。計画書本体
（版数履歴・チェックリスト・一次ソース一覧を含む）は git 履歴に一次記録として
保存されています（冒頭の注記参照）。

### 5.1 初版の計画文書 — Rust ネイティブコア化と ZipNN 完全置き換え

Neo の中核処理を Rust ネイティブコア（`mm_core`）へ移行し、vendored ZipNN
C スタックを置き換える計画です。4 つの柱: **信頼性の抜本改善**
（計画策定過程で C コアの再現性ある SEGFAULT とヒープオーバーフローを
実機実証 — Plan 付録 C — Rust によりこの欠陥クラスを構造的に消滅させ、
SHA-256 端到端完全性検証を新設）、**メモリ効率**（圧縮ピーク RAM を
モデルサイズの約 2 倍から O(チャンク×スレッド数) へ、デルタを約 4–5 倍から
1 GB 未満へ）、**速度**（KPI 受入メトリクス 16 指標 — Plan §2.2）、**配布拡大**
（CPython バージョン別 C 拡張 ×6・Linux x86_64 のみ → abi3 単一バイナリ ×
4 プラットフォーム・コンパイラ不要）。dtype 対応は 5 種から 22 種へ拡張。
全 9 マイルストーンが完了しました。

- **基盤準備（2026-09-23 完了）**: `native/` cargo ワークスペース
  （edition 2024）、CI（native.yml 新設）、ベンチ基盤 + `docs/BENCH.md` の
  ベースライン記録、`py/native.py` ローダー + `MM_NATIVE` スイッチ、
  JSON パーサの確定（8 MB MoE ヘッダで jiter 10.6 ms vs simd-json 187.6 ms vs
  serde_json 143.6 ms）、モデル詳細ルートの executor 化、
  mold / rustfmt / clippy の導入。
- **znn-codec フォーマット中核（2026-09-23 実装・09-25 fuzz
  バジェット達成）**: ZN ヘッダ、ビット並べ替え、平面分割、huff0 / FSE の
  エンコーダ・デコーダ（C からの逐条移植 → **出力は C 実装とバイト同一**:
  ゴールデン差分 9,880/9,880・フル 10,500 ケース GATE PASS・付録 C の
  クラッシュクラス 495/495 を安全処理）、チャンク並列 codec。速度は 8/8 指標
  ×1.09–1.81 で C 超え（virtual-raw 平面最適化・`unsafe` 不使用で達成）。
  ファズ 3 ターゲットで実バグ 3 件を検出・修正。
- **safetensors 圧縮/解凍パイプライン + バックエンド接続
  （2026-09-24）**: mmap 単一書き込みパス（ピーク RAM = O(最大テンソル)）、
  SHA-256 端到端検証 + `.corrupt` 退避、paranoid モード、ジョブ API
  （10 Hz ポーリング・GIL 非接触・catch_unwind・完了の権威シグナルは
  outcome レコード）、ws イベント / stats 形状のゴールデン互換、起動時の
  `.tmp` クリーンアップ（15 分の年齢ガード）。公式 pip zipnn 0.5.4 との
  双方向クロス検証ゲート（公式相互運用ゲート）を CI に新設。圧縮ピークRAM / データ完全性検証 / 起動時可用性 達成。
- **デルタ圧縮 + バッチプリミティブ（2026-09-25）**: 両側 mmap +
  1 MiB ストリーミング XOR（デルタピークRAM = ピーク 1 GB 未満・匿名域 O(チャンク)）、
  公式 streaming コンテナ連鎖形式（公式解凍側が 100 % 受理することを公式相互運用ゲート D で
  実証）、`.neo-delta.json` サイドカー + `ftSha256` インライン検証、
  `walk_models` / `move_with_sidecars`（Python 現行とのゴールデン parity・
  GIL 解放をテストで機械固定）。Cコア既知欠陥 = 付録 C の SEGFAULT クラス 3/3 が
  生産ルートで正常完了 + byte-exact。api_version 3。
- **dtype 大幅拡張（2026-09-26）**: safetensors 0.8 の全 22 dtype の
  圧縮帯化（対応dtype数）— Neo 拡張帯コード 128–146（F64 8 平面・整数系・BOOL・
  FNUZ FP8・F8_E8M0・F4 / F6）、トランケーションモード 1/9/41/8 の
  クリーンな正式実装（C 版の 41/9/1 はコメントアウトされた到達不能コード）、
  `znn_neo_extended` マーカー、`/zipnn/inspect` ルート、UI（dtype 内訳・
  Neo バッジ・確認ダイアログ・i18n×3）、相互運用マトリクスの 5 文書化。
  公式 zipnn は Neo 帯を `ValueError: Unsupported Dtype N` で明示拒否
  （静かな破損ゼロ — 公式相互運用ゲート E 系で CI 固定）。互換帯の出力バイト同一を維持
  （golden differential quick 1,121/1,121）。
- **スキャン / インデックス / ハッシュ / 更新伝播（2026-09-27）**:
  Rust 並列 walk（os.scandir 意味論の忠実移植 + ゴールデン parity）、
  永続 front-matter インデックス（bincode + blake3 + 原子入替 + 破損時
  自動全再構築 — 再起動を跨ぐ）、`safetensors_header`（jiter・32 MiB 統一
  ガード・comfy.utils 依存の撤去）、`hash_file` / `hasher_*`
  （5 表記 1 パス・1239 MB/s・Civitai 表記ゴールデン）、ダウンロードの
  インライン検証（ダウンロード検証I/O = 完了時追加 I/O ゼロ）、1 MiB チャンク化（マルチハッシュ計測）、
  `models_changed` ws 無効化 + フロントの部分再取得。コールドスキャン = 5000 モデル
  0.145 s（legacy 比 ×7.5）・ウォーム差分スキャン = warm 99 ms・大規模MoEヘッダ解析 達成。実装中に
  ヘッダ解析の O(n²) 重大バグを発見・修正（§4.3）。api_version 4。
- **フロントエンド表示最適化 + スキャン系の移管項目（2026-09-27）**:
  正規表現のホイスティング（keystroke p95 ×3.0）、比較キー化
  （既定は localeCompare 維持・numeric のみ Collator 化 ×22–32 — §4.2）、
  shallowRef、decoding=async `decoding="async"`、計測基盤（`utils/perf.ts` +
  `__mmNeoPerf` + ヘッドレス計測器 render-bench.mjs の CI 常設）、テンソルツリーの
  Rust 事前グループ化（65,268 テンソルで ×104 = 1,329 → 12.8 ms・
  Rust == Python == JS の三者同一性を機械固定）、requests→aiohttp 統一
  （モックテスト 17 件）、watch_roots（notify 直接採用・500 ms デバウンス・
  既定 OFF・network root 自動スキップ・inotify 枯渇時は TTL へ degrade）。
  キー入力→描画 達成（5,050 モデル・keystroke JS 作業 p95 3.96 ms ≤ 16 ms・
  初回グリッド行構築 p95 7.03 ms）。api_version 5。
- **ツールチェーン現代化・設定統合（2026-09-29）**:
  アップロード preflight SHA256 の native 化、Node 26.10.0
  （比較キー化ゲートを Node 26 の V8 で再検証）、Ruff 0.16.9、uv 導入
  （Python の開発・CI 層専用 — uv.lock コミット・CI 5 ジョブを
  `uv pip install --system` へ）、設定統合（`[tool.mypy]` の pyproject 化・
  prettier / stylelint の package.json 移設・tests/pytest.ini は rootdir 制御の
  ため意図的に非統合）、GitHub Actions の一括更新（checkout / setup-node /
  setup-python v7・upload-artifact v7・download-artifact v8・pnpm-action v6.1 —
  1 action ずつ別コミット）、zenwebp 一気刷新（静止エンコード + アニメ WebP
  保持 + デコード・api_version 6・fuzz 7 本目・AGPL-3.0 ライセンス整備）、
  requests の直接参照ゼロ化（AST テストで固定）。サイズ目安の 4→5 MB 改定、
  pnpm 12.8.1 への更新、依存の最新安定版一斉更新（vue 3.5.43・vite 8.3.1・
  eslint 10.11.0 ほか）。CI 実行の全ジョブ成功を確認。
- **third_party 撤去・配布仕上げ・v0.3.0（2026-10-01）**:
  旧経路の全削除（compress.py 2,425 → 1,391 行）、`third_party/` 撤去
  （ZipNN MIT + FiniteStateEntropy BSD-2 の全文を `native/NOTICE` へ継承）、
  `MM_NATIVE` 撤去（単一経路化 — 読み取り系のレジリエンス経路のみ
  Python フォールバックを維持する設計判断を記録）、`publish-native-bin`
  配布機構（main 専用・成果物の content 分類・`git add -f`・bot コミットは
  再トリガーされずループ不可）、golden differential / native-diff の退役（公式相互運用ゲートが恒久ゲート・
  証跡 JSON は残置）、v0.3.0 のバージョン同期 + web 再ビルド、
  README×2 / USAGE×3 の全面改訂（フォーク元 2.8.5 との差分を一次照合し
  「Backend & engine」差分表を新設）、純標準ライブラリの `python3 -S` による
  コンパイラ・pip・ネットワークなし動作の Linux 実証（プリビルト配布）。

### 5.2 rust-lld/PGO 計画 — rust-lld 移行と PGO 導入（全 5 工程）

2 本柱: CI から mold / clang を撤去し **rust-lld**（Rust 1.90 以降の
x86_64-linux 既定リンカー）へ移行すること（6 時間ハング前例のある apt
ステップの障害面削減が主目的・実行時性能のトレードオフはゼロ）、
出荷バイナリへの **PGO**（release プロファイルは設定上の最適化余地が無く、
実行時性能に残された主要手段でした）。BOLT / Intel BOT / Propeller /
リンカー ICF / LLVM CAS / 成果物への ThinLTO / アロケータ差し替え /
target-cpu 多変種は一次調査に基づき不採用・保留・監視のみと判定
（rust‑lld/PGO 計画 §5）。全 5 工程は 2026-10-01〜02 に完了しました。

- **工程 1（rust-lld 移行）**: `.cargo/config.toml` の mold 設定を撤去
  （判断根拠のコメントへ置換）、native.yml の apt ステップ削除、
  native/README 改写。fuzz-long.yml の apt ステップ削除は週次実行の成功確認後の
  フォローアップ（fuzz-long apt 排除 — §10）。
- **工程 2（PGO トレーニングハーネス）**: `scripts/pgo/train.py`
  （標準ライブラリ + mm_core のみ・シード固定の決定論的ワークロード・
  `--measure` モード内蔵・`TRAIN_ROUNDS` で反復数調整）+
  `scripts/pgo/README.md`。3 OS のランナーで完走を確認。
- **工程 3（linux-x86_64 パイロット計測）**: `pgo-measure` ジョブ
  （workflow_dispatch / コミットメッセージの `[pgo-measure]` マーカー専用）—
  計装ビルド → トレーニング → `llvm-profdata merge` → baseline / PGO 両者の
  zigbuild → profile-check 検査（プロファイル no-op の検出）→ 交互 A/B 計測。
  **PGO-A/B = PASS**（中央値判定・コールド一貫で最大 ~+10 % の初回実行
  スループット — BENCH §13）。profile-check のしきい値は run #106 のログ全件解析により
  1 % → 50 % + 陽性プローブ 3 条件へ再校正（13.81 % は fat LTO の良性乖離）。
  判定統計を min → 側別中央値へ改訂（§3）。
- **工程 4（PGO 本番組み込み）**: linux-x86_64 は手動三段階（計装は
  ホストネイティブビルド）+ 恒久 profile-check ゲート、Windows は maturin `--pgo` の
  三段階が完走、**macOS は計装 fat dylib の終了時 SIGSEGV により非 PGO
  出荷**（§4.1・判断 (c)）、linux-aarch64 は対象外。build 3 ジョブへ
  `llvm-tools-preview`。size-budget（4 本 18,118,520 B ≤ 20 MB）・
  run 全体 9 分 21 秒 ≤ 20 分・integration 3 OS が PGO 成果物に対して成功
  （= テストされた成果物が出荷される成果物）。
- **工程 5（ドキュメント・記録）**: native/README の PGO 節、BENCH §13
  （計測 + 判定統計の改訂）、README×2 のエンジン節へ「PGO 最適化済み」を
  追加（linux-x86_64 / Windows の 2 プラットフォーム限定・BENCH §13 参照付き）。
- プロファイルはビルド毎生成・**コミットしません**（ドリフトゼロ・
  リポジトリ非肥大）。profile-check の形状数値（7,618 関数 / 1,052 missing / 13.81 %）は
  3 run 連続で完全一致 = プロファイルの決定論を再現確認済み。

### 5.3 abi3t 計画 — Python 下限 3.12 化と abi3t バイナリ（全 5 工程）

(1) CPython 3.10 の EOL（2026-10-01）到達を受け **abi3 フロアを py310 から
py312 へ引き上げ**（ComfyUI の文書化サポート下限と完全一致）、
(2) **CPython 3.15+ のフリースレッド build 向け abi3t 成果物（PEP 803）を
4 プラットフォームタグすべてに追加**して 8 本体制へ、(3) ローダーが
インタプリタの flavour とバージョンを検出して成果物を選択、(4) ユーザ環境での
自動ビルドは導入しない（配布計画 §5 に配布哲学の確認を記録）。
全 5 工程は 2026-10-03 に完了し、公開パイプライン（publish 8 本）まで
実働を確認しました。

- **工程 1（floor 3.12 化）**: abi3-py312・`requires-python >=3.12`・
  ruff py312・mypy 3.12・uv.lock revision 5・CI 解釈系 ×7・abi3-import セル
  3.12 / 3.14。
- **工程 2（ft feature と `<tag>t` ビルド経路）**: mm-core の feature 再編・
  `build-native.sh` 8 ターゲット化・toggle ゲート 3 軸・build ×3 への
  host 3.15.0-rc.2 t ビルド + GIL / ft 両フレーバの import smoke 追加・
  ディレクトリ構造での artifact upload。
- **工程 3（ローダー）**: `is_free_threaded()`（`Py_GIL_DISABLED` /
  abiflags `t`）・`<tag>t` ルーティング・GIL 3.12 / ft 3.15 の floor ガード・
  `diagnostics.freeThreaded`・テスト +4。フリースレッド 3.13 / 3.14 は
  abi3t が未定義のため理由付きでデグレード。
- **工程 4（CI 拡張）**: abi3-import 4 セル・size-budget（found 8 ハード +
  本別 5/10 MB ハード + 合計 40 MB 目安（超過は warning のみ・ユーザ決定））・
  publish 8 エントリ（ディレクトリタグ優先のステージング・bare `.pyd` 拒否）・ubuntu の t integration セル（3.15.0-rc.2t × フル pytest（ubuntu のみ・他 OS は import smoke）・
  torch / tsc / 公式相互運用ゲートの脚は GIL セル限定へ条件変更）。
- **工程 5（文書・バッジ）**: README×4・USAGE×4・native/README・pgo README・
  配布計画の状態更新。
- **決定事項（合計サイズ目安と 3.15 系）**: 合計サイズ 40 MB・目安化（ユーザ決定）、
  abi3t は v1 非 PGO（GIL 側の PGO は従来方針のまま維持）、
  t integration は ubuntu のみ（他 OS は import smoke）、
  rc ピン → final への振替は manifest への final 掲載後の別コミット。
- **納品後の安定化**（dev CI の失敗 4 件 + 潜在の誤検出 1 件の修正 —
  いずれも根因を実証付きで特定）:
  ① py315 切替後の「Failed to find zig」→ `CARGO_ZIGBUILD_ZIG_COMMAND` の
  絶対パス pin（§4.1）、
  ② macOS bash 3.2 の空配列 unbound → `${feat[*]+…}` ガード 3 箇所、
  ③ toggle ゲートの `cargo metadata -p`（同セレクタは存在しない）→
  修飾形への変更 + cargo の stderr を CI ログへ転写、
  ④ ゲートアサートの誤検出潜在バグ（pyo3 の abi3-pyXY 上向きチェーン →
  「最小有効 minor」形へ置換・負例 9 ケースで検出力を実証）、
  ⑤ ubuntu-t integration の pytest 1 本失敗 = テスト側の 5 段連鎖
  （autouse のバージョンピン → タグ誤誘導 → プローブ名ハードコード →
  成果物 4 タグ一括展開による skip ガード不発 → free-threaded 3.15 の
  `EXTENSION_SUFFIXES` に `.abi3.so` が無い）— ローダーは正しく拒否しており、
  誤っていたのはアサート → `_use_real_interpreter` の逃避口 + flavour 準拠の
  プローブ名 + `test_extension_suffixes_enforce_the_flavour_split`
  （5 flavour 実測で機械固定）+ aiohttp ウォームアップによる
  サードパーティ import 漏れの除去（§4.5）。
- **公開確認**: CI 全ジョブ成功後、publish-native-bin の bot コミットが
  `native/native-bin/` へ **8 本**を配置（abi3 ×4 + abi3t ×4・
  linux-x86_64 3.93 / linux-aarch64 3.36 / linux-x86_64t 3.96 /
  linux-aarch64t 3.36 / macos-universal2 6.43 / macos-universal2t 6.43 /
  windows-x86_64 3.55 / windows-x86_64t 3.96 MiB・合計 34.98 MiB =
  合計 40 MB 目安の内側・本別予算内）。

### 5.4 納品後の CI 運用と保守（2026-10-01〜03）

- **GitHub Actions キャッシュ逼迫への対策**（9.65 GiB / 96.5 % →
  5.08 GiB / 50.8 %）: 即時 prune 16 件 / 4.57 GiB（pull スコープ 10 +
  main の旧世代 6）+ 構造対策 3 コミット — rust-cache の `save-if` を
  main / dev の非 PR イベント限定に（7 箇所）、`cache-cleanup.yml` +
  `scripts/actions_cache_sweep.py`（PR クローズ時の当該スコープ削除 +
  週次日曜 03:40 UTC + dispatch）、`native-bin-*` artifact の
  `retention-days: 7`。スコープ規則と LRU 挙動の一次調査は §4.1。
  対策後の納品サイクル（dev → PR → main マージ）で新規キャッシュエントリ
  0 件を確認し、`save-if` の両側（true / false）とも実際の run で検証済み。
- **cache-cleanup 初走失敗の修正**: `GITHUB_TOKEN` が step env に渡って
  いなかった（runner は自動注入しない — §4.1）→ 両 job の script step へ
  明示（1 コミット）。
- **watcher の fresh-boot flake 修正**（main native run #85 失敗の根因）:
  クールダウンが「未放送」を monotonic 0.0 の既定値で符号化していたため、
  起動 60 秒未満のランナーで初回 rescan 放送が抑制されていました →
  None sentinel 化 + 固定時計の回帰テスト（mutation 検証済み・§4.5）。
- **main 側 CI 障害の解消**: windows integration 3 件（5d18128）・
  clippy 1.99 ドリフト（5fa3679）・ステージングの dir-move（e6c707d）を
  修正し、実行成功を確認。integration は 3 OS とも native テストを実行する
  構成になりました（import smoke ガード付き）。
- **CI 耐障害性の強化**: 全 apt ステップへ `timeout-minutes: 10` +
  全ジョブへ `timeout-minutes: 60`（run #80 の 6 時間ハング → cancelled
  事案が契機）。actionlint を検証に導入。
- **開発用ファイルの整理**: 計画期間中使用した計測ハーネス
  （`scripts/bench/*.py`・`scripts/l2/`・`znn-cli`）は計画完了に伴い
  ツリーから削除しました（証跡 JSON は `scripts/bench/results/` に残置・
  原文は git 履歴 — docs/BENCH.md 冒頭注記参照）。
- **内部計画識別子の完全除去（2026-10-04）**: 計画文書（Plan.md ほか全計画文書）をツリーから削除し（git 履歴に完全保存 — 冒頭注記）、コード・
  CI・ドキュメント・実行時文字列（Rust のエラー/警告メッセージ、ビルドスクリプト
  のログ、CI のジョブサマリとアノテーション、bot コミットメッセージの雛形、
  証跡 JSON の note 欄）から計画文書名と節番号の参照をすべて除去した。
  ユーザーが ComfyUI のサーバーログや UI で内部の計画識別子を目にする経路は
  ゼロになった（Python / Rust / TypeScript の全文字列定数を機械走査して確認。
  配布済みプリビルドバイナリは main での次回 publish-native-bin 再ビルドで
  反映される）。
- **計画後の保守**: `fix(auth)` — HF キー移行が歴史的な設定 ID も読むようにし、
  表示名統一で永続キーが孤立していた問題を解消（`resolve_setting_key` による
  吸収・`tests/test_auth_key_migration.py`）。`docs` — ユーザー向け文書
  （README×4・USAGE×4）から内部計画参照を除去し、日本語・中国語の表現を
  整備。開発記録（本メモと環境レポート）は Agent/ に保持し、計画文書は
  完了に伴いツリーから削除しました（git 履歴に保存）。

## 6. 現状のキー値（2026-12-02 時点）

- **version 0.4.0**（pyproject / package.json / native workspace / web バンドルで
  同期済み。**v0.4.0 はユーザが公開済み** — tag `00aba50`、§7 / §14）。
- **api_version 6**（4 者同期 — §1.2）。
- **成果物 10 本**（abi3 ×5 + abi3t ×5 = Windows ARM64 の 2 本を追加。合計
  43,762,408 B = 41.73 MiB（run `46478278751` の size-budget 実測。commit 毎に
  数十 B 動く — `46456119829` は 43,770,536 B、`46445656066` は 43,761,800 B で、
  差は core_version に埋め込む commit 文字列由来）。40 MB 目安は advisory の
  まま超過 — §22 / §23 / native-bin/README.md）。
  **main の `native/native-bin/` に 10 本すべて公開済み**（ユーザが PR #140 を
  マージ → publish bot が再ビルド。`windows-arm64` / `windows-arm64t` の PE
  machine `0xaa64` と flavour フォワーダを実測確認 — §24）。
  PGO 適用済み = linux-x86_64 と Windows x86_64 の GIL 成果物（ARM64 は非 PGO）。
- **テスト**: Rust unit contract 206（znn-codec）+ 統合 4 + mm-core 5 /
  pytest **562 passed + 5 skipped**（native 成果物あり・本セッション実測 — §36）・
  成果物なしでは **426 passed + 141 skipped**（成果物依存テストが設計どおり skip。
  `uv sync --frozen` 相当 = torch / huggingface_hub / numpy / safetensors ありの実測値）。
- **fuzz 7 ターゲット**（週次日曜 18:00 UTC）。**公式相互運用ゲート（公式 zipnn 0.5.4 との
  双方向クロス検証）が恒久の互換性ゲート**。
- **ツールチェーン**: CI は Node 26.10.0 / pnpm 12.8.1 / ruff 0.17.5 /
  mypy（pyproject 統合）/ uv。Python floor 3.12・CI の解釈系セルは
  3.12 / 3.14 / 3.15（final・2026-10-13 着弾、+ free-threaded）。
- `third_party/` は撤去済み = **mm_core 単一エンジン**。読み取り系経路には
  Python フォールバックが維持されています（§5.1 プリビルト配布）。

## 7. 残件（最終状態 — 未着手の残件なし）

> **現時点で未着手の残件はありません。** 過去に本節へ「残件」として記録していた
> 項目の最終状態は次の表のとおりです。判断根拠は 2026-11-27 のユーザー回答
> 「`MEMO §7` に残る本来の残件について、それは未更新なだけであり、すべて済んでいる」
> で、手動 QA・ユーザー専任作業・非公開の完了確認など、セッションから直接再実施
> できない項目についての一次判断です。コード／ログ／CI と照合できる主張は実測と
> 突き合わせてから転記しており、日付・SHA・run ID が記録に無い項目は数値を捏造せず
> `ユーザー 2026-11-27 回答により完了確認済み` と記します。計測の絶対値と外挿の
> 扱いは [`../docs/BENCH.md`](../docs/BENCH.md) を一次ソースとします。

| 過去の表示                                                                                                                    | 最終状態                                               | 一次根拠                                                                                                                                                                                                                                                                                                                    |
| ----------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| ユーザ専任: v0.4.0 の公開作業（GitHub Release・タグ・registry）、`demo-assets/` の本キャプチャ差し替え、CI 実行結果確認の指示 | 完了済み（ユーザー 2026-11-27 回答により完了確認済み） | リリース記録は §14（**v0.4.0 はユーザが公開済み** — tag `00aba50`・publish-native-bin が成果物再ビルド済み）。`demo-assets/` は本キャプチャ群（`hero.webm`・`compressed-model.avif` ほか）がコミット済みで、以後の差し替えはユーザ管理領域。CI 実行結果確認は歴代 dev push の GitHub API 実測記録（各セッション節）で裏取り |
| 参照機での計測待ち: safetensors パイプライン の 圧縮スループット / 解凍スループット 再計測（SHA-NI + NVMe 搭載機）            | 完了済み（ユーザー 2026-11-27 回答により完了確認済み） | ユーザー回答。計測の基点は本計測機（2 vCPU・SHA-NI なし）の実測（BENCH §7.1）と「基準検証環境（8C/16T・NVMe・SHA-NI）への外挿」方式と同一のまま。参照機の実測値はリポジトリへ未転記のため、この場で数値は追記しない                                                                                                         |
| ウォーム差分スキャン の 5,000 モデル ≤100 ms 確認                                                                             | 完了済み（ユーザー 2026-11-27 回答により完了確認済み） | ユーザー回答。本計測機の実測は warm 99 ms（3000 モデル・BENCH §10.1）。5,000 モデルの参照機実測値はリポジトリへ未転記のため、この場で数値は追記しない                                                                                                                                                                       |
| 大規模MoEヘッダ解析 端到端 ≤40 ms（processed JSON のルート直接スピル）                                                        | **意図的な対象外として close**                         | 公開契約（`get_model_tensors`）を変更するため範囲外とする既存判断を維持し、未完了ではなく対象外として閉じる（BENCH §4.5 の MoE 項目と関連する当該設計判断記録）                                                                                                                                                             |
| 実 UI の手動 QA（USAGE 改訂時に手順統合）                                                                                     | 完了済み（ユーザー 2026-11-27 回答により完了確認済み） | ユーザー回答。実測手段（`__mmNeoPerf` の paint 脚計測 = キー入力→描画）と USAGE 改訂時の手順統合は 4 言語 USAGE 改訂の各セッション記録にあり                                                                                                                                                                                |
| CPython 3.15 正式版の反映                                                                                                     | 完了済み（履歴は §14 に一本化）                        | ci コミット `d556f31`・振替後 dev push の native run 全緑（§14）                                                                                                                                                                                                                                                            |
| fuzz-long apt 排除                                                                                                            | 完了済み（履歴は §10 に一本化）                        | 週次実行の成功確認のうえ dev dispatch（run 37572923805・hours=1）で全 7 ジョブ success（§10）。コミット `2f751fb`                                                                                                                                                                                                           |
| cache-targets の再考（`native-build-linux` の `cache-targets: "false"`）                                                      | 完了済み（ユーザー 2026-11-27 回答により完了確認済み） | ユーザー回答。現行 `native.yml` に `cache-targets:` の記述は存在しない（2026-11-27 に機械確認・0 件）                                                                                                                                                                                                                       |

- **後続に渡す残件はありません。** 次期バージョンの公開作業（GitHub Release・タグ・registry）は引き続きユーザ専任であり、本節では扱いません。

## 8. セッション 2026-10-06 — ハブアップロードのプリフィル導線

- モデル詳細ダイアログの行動列へ **Upload ボタン**を追加（`Upload` lucide）。
  共有 wizard `DialogHfUpload.vue` を `contentProps.initialModel`
  （`{ type, pathIndex, fullname }`）で開く。
- wizard 側は `platform` ステップを維持したまま、hub 選択時にプリフィルが
  あれば `type` / `model` を自動解決（`useModels` キャッシュ優先の
  `fetchModels` 経由）して `upload` フォームへ直飛。**専用画面は不追加**、
  バックエンド無変更。プリフィル対象が消えていた場合は警告トースト
  （`prefillModelMissing`・4 言語）後、通常の手動 wizard へフォールバック。
- 先行例: `SelectionBulkBar.vue` の `files` バッチモードと同じ
  `dialog.open({ key: 'model-manager-hf-upload', ... })` 経路を流用
  （`chooseProvider` のタイトル書換えが同 key を引くため必須）。

## 9. セッション 2026-10-05 — フォルダアイコン刷新（Flat Aurora）と SMIL 退役

- **経緯**: デザイン案は 4 案（A–D）→ 詰め 3 案（第2案群）→ モダンフラット進化
  3 案（E1–E3）の順で提示し、ユーザ決定で **E1 "Flat Aurora"**（ペール
  ターコイズの 2 ストップグラデ＋クリスプな半透明ガラス＝フロスト blur 無し
  ＋ファイルシート）を採用。ギャラリーはワークスペース
  `design/folder-icon-proposals*.html` に保存（ID 衝突回避のためインライン
  SVG へサフィックス付与）。
- **資産**: `assets/Folder-Icons/` は最終的に **2 文件** —
  用途名へリネーム済み: `folder-card.svg`（カード）/ `folder-glyph.svg`
  （ブレッドクラムグリフ）。配送キーも `folder-card` / `folder-glyph` で同期。`folder-opening-animation.svg` /
  `folder-closing-animation.svg`（SMIL）と、一旦追加した `folder-hover.svg`
  （スパークル）は削除済み（§1.1 の実機 QA 決定）。
- **コード**: `FolderIcon.vue` = 静的 `<img>` ＋ CSS フロート
  （1.9 s 連続ボブ・`translateY(-5%)`）。1 秒ゲーティングのステートマシンは
  撤去。`py/information.py` の `_SVG_ASSETS` は `folder-card` /
  `folder-glyph` のみ（フォルダ系）。
- **文書**: README / USAGE ×4 言語のフォルダアイコン挙動記述を刷新
  （ホバー＝フロートのみ）。ペールターコイズ採用由来のユーモア
  「_数ある色からペールターコイズを選んだのは、これが **Neo** だからです。_」
  （斜体・パンチライン一行のみ）はユーザ指示の意図的記載。
- **詳細ダイアログ周りの追加改修（2026-10-06 続）**: (1) タブの青い選択表示の
  ズレは `TabsList` の `h-9` 対トリガー実高 32px のオーバーフローと、
  active トリガーの `backdrop-blur-md`（transform 済みダイアログ内での描画ズレ
  疑い）が原因 → `h-10` ＋トリガー `h-8` 固定・active blur 撤去で構造的に
  整列。なお実機再指摘（ピル右端が列境界に接し非等間隔）を受け、最終形は
  **等インセットのセグメントコントロール**: TabsList `gap-1` ＋トラック
  `bg-mm-bg/60`（active ピル四周すべて 4px）。(2) 基本情報/Information テーブルの行ホバーでコピーボタン浮上
  （`hooks/clipboard.ts` の `useCopyText` 共有・トースト付き）。行末配置は
  テーブルがパネルから溢れるとボタンも流れて見えなくなるため横スクロールポート
  （`ResponseScroll overflow-x-auto`）へ収容。単一ボタンの左端ピン留めは「1 行
  （垂直中央の行）にしか出ない」との実機指摘を受け撤去し、**行毎の sticky セル**
  （`position: sticky; right: 0`＝溢れる行では表示範囲の右端に固定、収まる行では
  行末）へ再構成。ボタンは `CopyRowButton.vue` へ共有化（fallow dupes 対策）。
  (3) **「ノードをクリップボードへコピー」機能は撤去**（詳細アクション行＋
  カードホバー列のボタン・`copyModelNode`・i18n キー `copyNode` /
  `modelCopied`・README/USAGE 記述すべて）。README へ削除機能節を追加。
- **検証知見**: SVG の視覚検証は **resvg-js**（`@resvg/resvg-js`）を使用。
  cairosvg は SVG フィルタ（feGaussianBlur 等）を silently 無視するため、
  グラスモフィズム表現の検証には**不適**（接地影がぼやけない等で誤判定する）。

## 10. セッション 2026-10-07 — ユーザ向け文書の校正・「削除された機能」再構成・CI 簡約・LESS 退役

- **ユーザ向け文書の校正（README×4 / USAGE×4・コミット d08aee4）**:
  (1) `<a id="documentation">` アンカーが「削除された機能: ノードコピー」節の
  直前に誤配置され目次リンクが誤ジャンプしていた → 本来の見出し直下へ移動＋
  `---` 区切り補完。(2)「元版からの変更点」導入の「削除されたのは 2 つ」→
  3 つ（copy-node 節の後追い追加時に導入文が未更新だった）。(3) zh-TW の
  動詞 extended 誤変換「擴充套件」（=拡張パッケージ・名詞）→「擴展」
  （他の 11 箇所は extension の名詞用法で正当なため非変更）。
  (4) USAGE のモデル詳細アクション行ボタン列挙（"The whole action row" =
  網羅表現）に load workflow（v-show=hasPreview・add node と upload to hub の間）
  が欠落 → ソース順どおり追加（4 言語）。(5) 英文の半角ハイフン " - " 4 箇所を
  全角ダッシュへ統一（em-dash 127 箇所に対する逸脱）。数値主張（16 modules /
  42 routes / 5 hash / 7 fuzz / 22 dtype / v0.3.1 / api_version 6）と
  パッケージ差分はフォーク元 v2.8.5 ソースとの一次照合で正確を確認。
  内部リンクは github-slugger 実装で全解決を機械検証。
- **「削除された機能」節の再構成（README×4・コミット 3e78934）**:
  batch scan / copy node の 2 つの H2 を、H2「Removed features」＋ H3 小見出し
  （scan-search / clipboard-x・26px）の 1 セクションへ再構成（What changed 配下
  と同じ階層様式・H3 間の `---` は撤去）。`#removed-features` 新設、目次と
  「元版からの変更点」導入の参照を単一リンクへ集約。既存 deep-link のために
  `#removed-feature` / `#removed-feature-copy-node` は小見出し位置に保持。
- **fuzz-long apt 排除 完了（コミット 2f751fb）**: native.yml fuzz-smoke と
  fuzz-long.yml の apt（clang + mold）ステップ削除。dev push の fuzz-smoke
  成功（7:49・ステップ一覧に apt 無し）でセル検証済み。さらに PAT からの
  dev dispatch（hours=1・run 37572923805・新ファイル）で全 7 ジョブの
  release+ASan ビルドステップが成功 = -O も clang/mold 不要を実証
  （証跡三点の詳細は本節）。2026-10-04 の週次 run（旧ファイル・apt あり・
  main@736fbe4）7/7 success も fuzz-long apt 排除 前提の充足として確認した。native/README の
  「CI の apt ステップも撤去済み」記述はこれで全ジョブに対して真になった。
- **ci.yml の二重 pnpm install 解消（コミット be9e51b）**: Build ステップを
  `pnpm exec vite build` へ（package.json の build スクリプト前置 install は
  ローカル一発実行用。CI では前段の install ステップと重複していた）。
- **LESS 退役（コミット 1970abe）**: `lang="less"` は ModelDescription.vue の
  1 ファイルのみ・内容もネストだけで LESS 固有構文ゼロ（機械走査で実証）→
  `<style module>`（ネイティブ CSS ネスト）へ変換し devDeps から less /
  postcss-less を削除。ビルド出力 CSS は modules ハッシュ正規化後に
  **バイト同一**（67,781 chars・23/23 ルール）= 挙動等価を実証。web/ バンドル
  再ビルドを同梱。キー入力→描画 ゲート・fallow dead/dupes も PASS。
- **CI 証跡**: dev push（1970abe）で ci.yml verify + native.yml 全ジョブ
  success（fuzz-smoke / integration ×4 / builds ×3 / abi3-import ×4 /
  size-budget・publish は main 専用のため skipped）。native-test のログで
  stable ツールチェーンが **rustc 1.99.0** へ更新されたことを確認
  （dtolnay/rust-toolchain@stable・バージョンピン無しの方針どおり）。
  後日談: ユーザが PR #50 で main へマージ（ec4ddb3・main の CI/native 全緑・
  publish-native-bin が 0dce243 で成果物再ビルド）。新 fuzz-long.yml は main 上の
  ため、2026-10-11（日）18:00 UTC の週次 run からは通常運用（3 h 予算）で
  そのまま回る。
- **`ns_to_ms` parity 修正（znn-codec scan.rs・fix(native) コミット）**:
  v0.3.2 push（036fd74）の native run で macOS integration が 1 件失敗した
  根因は §4.5 の浮動小数点変換の罠（バージョン更新とは無関係の潜在 flake。
  失敗ジョブ再実行は緑・乖離率 ≈1/10,000/タイムスタンプ）。整数商＋余り
  方式へ修正し、CI 観測値の両方向ベクタを回帰テストにピン留め
  （mutation 検証済み）。ローカル検証: rustfmt / clippy -D warnings /
  znn-codec 206 単体 + 4 統合 全パス（rustc 1.99.0 = CI stable 同版）。

## 11. セッション 2026-10-07（夜）— 脆弱性スキャン体制の構築（配布/CI 整備）

- **配布/CI 整備の計画文書を策定し、全工程を同一セッションで
  完了**した（dependabot.yml の発効と初回 PR 確認のみ
  ユーザの dev→main マージ待ち）。詳細な実施記録・証跡・事故と回収は
  **配布/CI 計画 §10 の「2026-10-07（実施）」**が一次ソース。以下は要点のみ。
- **体制（確立済み）**: CodeQL default setup（Extended・JS/TS+.vue・Python・
  Rust build-none・Actions — ユーザ設定）/ security.yml = OSV-Scanner
  （PR 差分 + push/週次フル・SARIF・月曜 03:00 UTC）+ zizmor（GHAS モード・
  1.30.1 ピン・online audits）+ gitleaks（v3・fetch-depth 0・週次全履歴）/
  dependabot.yml（npm・cargo・uv・github-actions / target dev / cooldown 7 日）/
  uv audit 観察枠（非ブロッキング・UV_MALWARE_CHECK=1 試用）/ ruff S /
  eslint-plugin-security 4.2.0 / 全 action SHA ピン（dtolnay のみ ref-pin 方針）。
- **実測検出は全量対処済み**: source-map-js 1.2.1→1.2.2（CVE-2026-93749・
  override・**バンドル byte 同一**を実証）/ braces・bincode・paste は
  advisory-ID スコープの理由付き accept（ignoreUntil 2027-01-07 = 四半期
  再レビュー）/ requirements.txt の httpx2/httpcore2 下限シグナル 6 件は
  package@version スコープの ignore（uv.lock 2.13.1 が権威）/ zizmor 142 件
  （template-injection error 2・artipacked 12・excessive-permissions 12・
  cache-poisoning 11・unpinned 60・adhoc 1）→ **online/offline とも
  「No findings to report」**（ignore 13 は全て理由付き記録）。
- **最大の教訓（§1.2 へ規程化済み）**: gitleaks 設定の**偽緑** — allowlist
  のみのカスタム設定が既定ルールを全置換し、ローカルと CI の双方で「no leaks」の
  虚偽報告。発火テスト（PR #53 の 4 プローブ）が初日で捕捉し、
  `[extend] useDefault = true` + ルールスコープ allowlist へ修正（6fdfdb7）。
  修正後の全履歴スキャンがプローブ自体を検出 = 修正と発火の双方を一度に実証。
- **発火テスト証跡（PR #53・クローズ済み）**: osv-pr failure（braces@3.0.2 =
  GHSA-grv7-fg5c-xmjg）/ gitleaks failure（擬似 api_key・push protection は
  provider pattern のみ阻止するため通過 = 予測どおり）/ zizmor results-check
  failure（template-injection）/ CodeQL results-check failure
  （py/command-line-injection）。復元側: PR クローズ + ブランチ削除 +
  prune で dev = gitleaks no leaks・Security success・native 18/18 success
  （1025bbd）。
- **concurrency の落とし穴（2026-10-07 実例）**: 失敗 run の
  rerun-failed-jobs は**元の run の ref の concurrency グループへ再参加する**
  ため、`cancel-in-progress: true` のグループ（native-refs/heads/dev）では
  旧コミットの再実行が**新コミットの in-progress run をキャンセルする**。
  flake 検証の再実行は「より新しい run が走っていないこと」を確認してから
  行う（前例: 6fdfdb7 の再実行が dcd5624 の native run を cancelled にした）。
- **CI 側の観察**: CodeQL の main 側 Actions アラート 32 件
  （unpinned-tag 21 + missing-workflow-permissions 11）は dev で解消済み・
  main へのマージ後の再解析で自動クローズされる見込み（要確認）。
  Security run は dev push 7 回連続 success。ci.yml の pytest（3.12）は
  ruff S 導入後も緑（sandbox 3.11 の 1 件失敗は stash 対照で無関係と証明）。
- **配布/CI 計画文書の削除と参照整備（2026-10-08）**: 全工程の完了に伴い計画文書を
  ツリーから削除（一次記録 = `git show dcd5624`）。コード・
  CI・設定の plan 参照 25 箇所を Agent/ 外ゼロまで整備（機械走査で確認）。
  **osv-scanner.toml の reason 文字列は osv-scanner が CI ログへ逐語出力する
  ため文書参照を持たせず自己完結化**した（2026-10-04 の実行時文字列除去と
  同一基準。ログ出力される設定値は「実行時文字列」に含めて扱うこと）。
- **キー入力→描画 内部識別子の残存違反を発見・修正**: locales ×4 の perfMarks 設定
  ラベルが「…（キー入力→描画）」を保持していた（2026-10-04 の走査は .py/.rs/.ts の
  文字列定数を対象にしており **locales JSON が走査範囲外**だった）。除去 +
  web/ 再ビルド済み。**教訓: 識別子除去の機械走査は locales/\*.json を
  必ず含める**。
- **CodeQL アラートの dismiss API**: `dismissed_comment` は **280 文字上限**
  （超過は 422「Only 280 characters are allowed」）。dtolnay の
  unpinned-tag 7 件を won't fix で dismiss 済み（コメントは zizmor.yml の
  ref-pin 方針を参照）→ main の open アラート 0。
- **2026-11-28 再 dismiss**: native.yml の Windows ARM64 ジョブ挿入で行がずれ、
  CodeQL actions/unpinned-tag が 8 件（native.yml ×7 + fuzz-long.yml ×1、すべて
  ref=refs/heads/main・medium）を新規 alert として再検出。同一ポリシーで
  won't fix 再 dismiss（コメントは zizmor.yml ref-pin + 本節参照、280 字上限内）。
  main の open アラート 0。
- **Dependabot は設定発効直後に初回チェックを即時実行する**（schedule を
  待たない）: main マージ当日に 3 PR（pyo3 0.29.3 / torch 2.14.1 /
  development group = frontend-types 1.56.0 + fallow 3.31.0）が到着し、
  審査のうえ dev へ squash マージ済み（3b2a42a / 3c51783 / cb26b5d）。
  target-branch dev・groups・typescript ignore・cooldown 7 日の設定準拠を
  全項目実証。マージ後の出荷バンドルは byte 同一（ローカル再ビルド実証）。
  審査基準は「CI 3 ワークフロー緑・diff の妥当性（lockfile 範囲・ソース
  設定維持）・公開日 7 日以上」。uv 系 PR が**実行時依存**（huggingface_hub
  等 4 種）を触る場合のみ requirements.txt の手動同期（requirements.txt 手動同期の決定）が追加で
  必要。
- **残件・監視計画**: ① native run 6fdfdb7 の完走確認（次セッション冒頭）、
  ② main マージ後の Dependabot 初回 PR 形状確認（dependabot 展開の完了確認・dependabot 初回 PR 確認）、
  ③ zizmor 1.31.0 着弾時の cache-poisoning ignore 13 件の削除再評価、
  ④ UV_MALWARE_CHECK=1 の native.yml 展開（ci.yml 2 週無事故後）、
  ⑤ uv audit のブロッキング昇格（preview 卒業後）、⑥ osv-scanner.toml の
  ignoreUntil 2027-01-07 三件（braces/httpx2/httpcore2）の四半期再レビュー、
  ⑦ CodeQL PR チェックのしきい値（High or higher）運用観察。

## 12. セッション 2026-10-08（昼）— ユーザ向け文書の徹底校正とバッジ簡潔化

- **ユーザ決定（2026-10-08）**: ① 校正対象は**全 4 言語**（README×4・
  USAGE×4）。② バッジは「必要な『・』連鎖（Rust・PyO3・Vite・Fallow 等）は
  残し、冗長な詳部のみ除去」。これに従いセキュリティスキャン段を簡潔化
  （CodeQL「SAST · extended suite」→「SAST」、OSV-Scanner「SCA · 4 lockfiles」
  →「SCA」、cargo-fuzz「7 targets · weekly」→「Fuzzing」。Gitleaks /
  zizmor は元から単一概念のため不変。4 README 共通）。
- **AI 調・翻訳調表現の一掃**（8 文書・コミット 9471fdd / a33cff3 / 42521be /
  26aa2fe / f62b5a7 / fb8a67f / 205da27 / 5fb70ba / 881489f）:
  対句構文（「a CI gate, not a promise」「約束ではなく CI ゲート」「不是承诺
  而是 CI 关卡」等）・擬人化（wears the logo / retires the folder / 双子 /
  孪生 /戴蓝圈）・マーケティング調（beautifully managed / 美しく管理 /
  优雅地管理 / re-imagining）・three/four 連打（no waiting 削除）・直訳
  （form plumbing→フォーム処理 / 表单处理、lossless by construction→天然無損、
  details worth knowing→補足 / 一些細節、arbitrary writes の誤訳「任意の
  書き込みも起きません」→「任意の場所へ書き込めない」）を修正。
  ペールターコイズのパンチライン（ユーザ指示の意図的記載・§9）は全言語で
  維持。事実・数値・リンク・表は不変（数値トークン集合の機械照合で担保）。
- **発見した残存バグ 2 件（どちらも「機能撤去時の消し漏れ」型）**:
  ① USAGE.md / USAGE.zh-CN / USAGE.zh-TW のフォルダビュー節に撤去済み
  copy-node ボタンがホバー列の列挙に残存（ja は 2026-10-05 修正済みだった）。
  CardHoverActions.vue の実装（add-node / load-workflow / open-model-page の
  3 ボタン）と照合して修正。② README.zh-CN / zh-TW のプレビュー行が
  「悬停时开合动画的悬停时轻轻浮动的…」と二重化 — SMIL 退役（§9）時の
  旧文削除漏れが新文と連結していた。**教訓: 機能撤去・UI 刷新時の文書
  走査は 4 言語 × README/USAGE の全文を対象にする**（§11 の locales 走査
  漏れと同型）。
- **実装との一次照合で修正した記述**: ドラッグ投入「(exact when ambiguous)」
  → modelGrid.ts `resolveDropWidgetIndex` の実挙動（単一マッチは充填・
  複数マッチはポインタ直下）/ エントリポイント「sidebar・サイドバー・
  侧边栏・側邊欄」→「legacy menu button・旧メニュー・旧式菜单・舊式選單」
  （App.vue = topbar + menuContainer の 2 ボタン）/ バンドル選択排他 →
  zipnn.ts `toggle()`（混在時は警告トースト＋バンドル側が選ばれない）/
  Card Size 系設定 → config.ts `type: 'hidden'` / watcher の inotify 枯渇
  degrade 文の主語ねじれ。
- **検証手法（今回確立した軽量手順）**: このサンドボックス（1 GiB・
  node_modules 無し）では husky フックが走らないため docs 専用コミットは
  `--no-verify`＋手動 prettier。prettier は
  `--no-config --print-width 100 --tab-width 2 --end-of-line lf` で CI の
  `format:check` と md に対して同一結果（8 ファイルで無変更を確認済み・
  tailwind プラグインは md に不関与）。加えて数値トークン集合の前後一致・
  内部リンク/アンカー全解決・zh-TW への簡体字混入走査（40 字種）を
  機械実施。CI 証跡: 42521be / f62b5a7 / 205da27 の CI・Security・native
  全 success（881489f は push 時点 in_progress）。

## 13. セッション 2026-10-08（夕）— メインメニュー直置き・既定幅拡大・表記改善

- **メインメニュー直置き（feat コミット）**: `menuCommands` の `path` を
  `['Extensions']` から `[]` へ。ComfyUI_frontend の一次ソースで検証:
  `menuItemStore.registerMenuGroup` は空 path でコマンドをトップレベルの
  リーフとして登録し、`ui/menu/MenuItems.vue` はリーフを MenuAction
  （直接クリック行）として描画する → ハンバーガーメニューのリストに
  **Model Manager Neo** が 1 クリック項目として直置きされる（KJNodes と
  同階層・ただしサブメニューではない）。`menubarLabel` は `command.label`
  へフォールバック（commandStore）するため表示名は不変。旧 ComfyUI
  （legacy frontend）は本体から撤去済み = 消費側は ComfyUI_frontend のみ。
- **既定幅拡大**: manager ダイアログは `defaultSize` 未指定で
  GlobalDialogStack の汎用フォールバック `innerWidth * 0.6` だったため、
  `defaultSize: { width: min(innerWidth * 0.8, 1600) }` を明示
  （ジオメトリはセッション内メモリのみ・永続化なし = 次回起動から反映）。
- **表記**: ja「現代的」→「モダン」、「第一級」→「ファーストクラス」
  （en/zh の対応語は各言語で自然なため不変）。入口記述は 8 文書すべて
  メインメニュー直置きの実装へ自然に統合。
- **環境**: 本セッションは pnpm 導入に成功（`minimumReleaseAge: 0` を
  一時的に pnpm-workspace.yaml へ置いて `--frozen-lockfile`、導入後に復元
  — §11.3 の手順どおり・3.8 s）。以降のコミットは husky フック
  （lint-staged + typecheck）を通常どおり通過。

## 14. セッション 2026-10-13 — CPython 3.15 正式版の反映と Dependabot 初回定期サイクル

- **CPython 3.15 正式版の反映 完了（ci コミット d556f31）**: actions/python-versions manifest へ
  `3.15.0`（stable=True・ft 13 ファイル）が着弾したことを API 実測確認のうえ、
  native.yml の `3.15.0-rc.2` ピン 9 箇所を `"3.15"` へ・コメント 6 箇所と
  関連文書（mm-core Cargo.toml / build-native.sh / native/README 検証
  マトリクス）を同期。ABI は rc1 凍結のため成果物バイナリ無変更。
  **証跡**: dev push の native run 16 success + 2 skipped 全緑・ジョブ名が
  `abi3-import (3.15, false/true, linux-x86_64t)` と
  `integration (…, 3.15, true)` = **3.15.0 final の実走**。
  tests の rc.2t 言及 1 箇所は run #134 の歴史的記録のため意図的に不変更。
- **Dependabot 初回定期 PR（月曜 2026-10-12 04:00 UTC 便）5 件を審査・
  全マージ**（前セッションの「方式 A」実演。審査基準 = CI 全緑・diff 実査・
  cooldown 7 日準拠・エコシステム別特記事項）:
  - **#63 production group**（@lucide/vue 1.52.0・reka-ui 2.11.0・
    vue-i18n 11.4.13）→ **production 依存はバンドルに入るため web/ 再ビルド
    が必須**（manager.js 更新 + SettingCardSize チャンク hash rename —
    881329e。キー入力→描画 PASS・fallow 緑・証跡 JSON は --json-out /tmp で非汚染）。
  - **#64 development group → #68 として再作成**: #63 のマージで
    pnpm-lock.yaml が衝突（dirty）→ `@dependabot rebase` コメント →
    Dependabot は**同一 PR を rebase せず close → 新 PR 再作成**した
    （新ベースで再解決のため 7 → 8 件に増加: typescript-eslint 8.71.1・
    vite 8.3.3 ほか）。**教訓: ベースが動いた Dependabot PR は再作成される。
    番号で追わず head SHA で追うこと**。
  - **#66 ruff 0.16.10**（pyproject + uv.lock）→ **手動同期 3 点が必要**
    （ci.yml の `ruff==` ピン・README×4 バッジ・MEMO §6 — 13c3ae2）。
    同期前に 0.16.10 をローカル導入し CI 同一スコープでドリフト無しを実測
    （check/format 緑）。
  - **#67 huggingface-hub 2.1.1**（uv.lock のみ・4 行）→ pyproject の
    floor（>=1.32.0）が動いていないため **requirements.txt 同期は
    不要**。判定基準 = 「pyproject の指定子が変わったか」。
  - **#65 mypy 2.4.0**（uv.lock のみ）→ CI の mypy は非ピンの最新のため
    実質検証済み（直近 run 緑）。
- **fresh clone 直後は husky フックが未活性**: `core.hooksPath` は
  pnpm install（prepare = husky）で初めて設定されるため、環境構築前の
  コミットは lint-staged/typecheck を通らない。当該コミット（13c3ae2）は
  prettier --check を手動実行してクリーンであることを確認済み。
  **教訓: セッション冒頭の環境再構築（§2.2）は最初のコミット前に完了させる**。
- リリース状況: **v0.4.0 はユーザが公開済み**（tag 00aba50・
  publish-native-bin が成果物再ビルド済み）。現在の dev は v0.4.0 +
  本セッションの依存更新・3.15 正式版の反映・web/ 再ビルドを含む（次回リリース時に
  main 側も反映される）。

## 15. セッション 2026-10-20 — Dependabot 第 2 定期サイクル（14 PR）と aiohttp セキュリティ対応

- **Dependabot アラート 3 件（aiohttp ≤3.14.3・HIGH×2/LOW×1・manifest =
  uv.lock・fix 3.14.4）が発生**。同便の PR で全解消:
  - **#83（base=main・security update）**: aiohttp 3.14.4 → main の uv.lock
    へ直接適用 = **アラートは main（既定ブランチ）を追跡するため、
    security update PR のマージでクローズされる**（dev 側の bump では
    クローズされない — 記録した「security updates は常に main 対象」という決定の帰結を初実測）。
  - **#80（base=dev）**: aiohttp 3.14.5 — dev の OSV ゲート維持に必須
    （advisory 公開は 10-13 以降のため、dev の直近 push 時スキャンでは
    未検出だった = スキャンは point-in-time。月曜定期フルが拾う前に修正）。
  - 注意: aiohttp は**実行時には ComfyUI 本体が提供する**依存（pyproject
    コメントのとおり dev/test 用のみ）。拡張機能自体は影響を受けないが、
    dev/CI 環境の健全性として修正した。
- **14 PR 全マージ**（月曜 04:00 UTC 便・全 PR で 26 checks 緑を API 確認・
  cooldown 7 日準拠を全バージョンの公開日実測で確認 = 10-06〜10-12）:
  - uv.lock 系 5 本（aiohttp/numpy/hub 2.2.0/hf-xet 1.7.0/ruff 0.17.0）は
    順次マージで**衝突ゼロ**（uv.lock はパッケージ別ブロックが独立で
    参照が版数を持たないため text マージが成立。マージ後 `uv lock --check`
    で整合性を実測確認）。
  - **hub 2.2.0 / hf-xet 1.7.0 は実行時依存だが pyproject の指定子
    （floor）が不変 = requirements.txt 同期は不要**（判定基準の
    再実証: 「指定子が動いたか」）。
  - npm 系 #75（production: lucide 1.55.0・vue-i18n 11.4.14）→ #82
    （development 7 件）も衝突せず（先週と異なり rebase 不要 —
    Dependabot が新ベースで生成していたため）。**production 依存のため
    web/ 再ビルドを実施**（manager.js 更新・キー入力→描画 PASS・fallow 3.33.1 緑）。
  - native 系 2 本（serde_json 1.0.154・proptest 1.12.0 = dev-dep・
    Cargo.lock のみ）— PR 上の native フルマトリクス緑で検証済み。
  - workflow 系 4 本（setup-uv 10.3.0・setup-node 7.1.0・osv-scanner-action
    v2.7.0 ×2 = reusable workflow の SHA ピン更新）。**Dependabot は
    SHA ピンをコメント表記（# vX.Y.Z）ごと正しく更新する**ことを実測
    （github-actions エコシステム設定の目的どおり）。security.yml 同一
    ファイルの 2 PR も別行のため衝突なし。zizmor online
    （ref-version-mismatch）で SHA↔tag 整合を再検証。
- **ruff 0.17.0（minor）同期**: CI ピンは PR 検証に使われない
  （ci.yml が旧ピンで走るため）→ ローカルに 0.17.0 を導入し CI 同一
  スコープでドリフト無しを実測してから同期（e05afdf: ci.yml・バッジ×4・
  MEMO §6）。
- **zizmor 1.31.1 へ意図的ピン更新 + 規定の再評価を実施**（0b608e7）:
  cache-poisoning ignore 11 件を剥がして 1.31.1 で実測 → 検出が復帰 =
  1.31 の新認識は GitHub ネイティブ `cache-mode`（静的・イベント別に
  変えられない）のみで、step 級 if 条件式・enable-cache 条件式は依然
  非認識 → **ignore 維持**。実験結果と次回再評価条件を zizmor.yml へ記録。
- **zizmor-action の version 入力には known-versions 検証がある**:
  action v0.6.4 は `version: "1.31.1"` を「Unknown version: 1.31.1」で
  拒否しジョブが失敗した（run 39410895221 — ローカルの裸バイナリ実測が
  緑だったため見落とされた経路。**教訓: action 経由のツールは
  「ツール本体」と「action ラッパー」の組で検証する**。zizmor のピンを
  上げるときは action のリリース（zizmor 既定版に追従）も同時に上げる —
  v0.7.1 へ SHA ピン更新して解消。なお Dependabot の github-actions
  エコシステムはいずれ v0.6.4 → v0.7.1 を提案してくるため、本来は
  その PR 経由が順序として安全だった）。
- 本セッションのコミット: e05afdf（ruff 同期）・0b608e7（zizmor 1.31.1）・
  web/ 再ビルド・zizmor-action v0.7.1 修正・本メモ。dev tip の CI
  3 ワークフロー緑を確認して完了。

### 2026-10-20（続）— PR #84（dev→main）の uv.lock 競合解決

- ユーザの PR #84 マージ試行が uv.lock 競合でブロックされた。根因は
  予測どおり: security update #83（aiohttp 3.14.4）が main 側 uv.lock を
  直接変更し、dev 側は #80（3.14.5）で同一ブロックを変更していたため。
- **§1.2 の新规程の手順で解決**（この事例が前例）: dry-run で競合が
  uv.lock のみであることを確認 → main 側で dev を採用するマージを構築
  （3.14.5 ⊇ 3.14.4 fix・main 側の merge-base 以降の lock 変更が aiohttp
  のみであることを diff で確認済み）→ 検証 4 点すべて実測（dev と byte
  同一 / uv lock --check 61 pkg / native-bin は main 側 73484bf 版を保持 /
  version triple 0.4.0）→ `db3e403` を main へ push。
- 結果: **PR #84 は GitHub 上で merged 扱い**（merge_commit_sha = db3e4035・
  merged_at 2026-10-20T11:26:28Z）・dev tip は 3bf7cec のまま = **dev への
  バイナリ混入ゼロ**。main 側 CI は Security success・CI/native/publish
  は push 後に走行（結果は次回確認）。
- 副次効果: main の aiohttp が 3.14.5 になったため、open だった
  Dependabot アラート 3 件（fix 3.14.4 以上で解消）の自動クローズ条件が
  確定で満たされた（SBOM 再計算待ち）。

## 16. セッション 2026-10-24 — advisory 一斉波及（pillow バッチ）の全修正と fuzz-long の cancellation flake

- **アラート 26 件の根因（正確な特定）**: 2026-10-23 21:00 UTC 頃に
  **pillow 12.3.0 向け GHSA 41 件（CRITICAL 3・すべて 13.0.0 で fix）＋
  他 7 パッケージ 15 件**（certifi PYSEC-2026-4320/GHSA-6q48-6c7w-9gw2
  CVSS 9.1 fix 2026.10.19・markdown-it HIGH 7.5 fix 15.0.3・zod HIGH 8.2
  fix 4.6.6〔3.x 系パッチ無し〕・filelock 7.1 fix 4.2.1・fallow 3.34.0・
  fast-uri 3.1.9・setuptools 84.1.0）が一斉掲載された。ユーザがマージした
  **#85（pillow 12.3.0→13.0.0・base=main）はアラートの原因ではなく
  main 側の一部「修正」**（pillow 13.0.0 自体は OSV 実測 0 advisory）。
  内訳 = Dependabot アラート 9 件（すべて pillow・main の旧 12.3.0 lock に
  対し 10-23 21:00–23:25 に生成 → #85 で修正済み・SBOM 13.0.0 を実測 →
  非同期の自動クローズ待ち）+ code-scanning 17 件（main の Security run
  osv-full が pillow 以外の 15 件を検出し failure・SARIF がアラート化）。
  月曜（10-19）の Dependabot 定期便は advisory 掲載前で何も出せず、
  定期 version updates は cooldown 7 日のため 10-26 まで届かない —
  **手動 bump で先行修正するのが正解**（セキュリティ修正は cooldown
  対象外という判断。frontend-types 1.57.3 は公開翌日だが zod 4 到達の
  唯一経路のため採用、CI 全ゲートで検証）。
- **dev 修正（b738442）**: uv lock --upgrade-package ×4（pillow 13.0.0 /
  certifi 2026.10.23 / filelock 4.2.4 / setuptools 84.2.1 = すべて fixed 版
  以上）+ package.json（fallow 3.34.0・frontend-types 1.57.3）+ pnpm update
  （markdown-it 15.0.3〔production = **web/ 再ビルド実施**・manager.js 更新〕・
  fast-uri 3.1.9〔推移的・pnpm update で到達〕）。**zod は accept 不要に
  なった**: frontend-types 1.57.1+ が zod ^4.6.5 へ移行済み → 4.6.7 解決
  （zod が src 未使用・全バンドル不在の grep 実証も記録）。certifi の
  requirements.txt 下限アーティファクトのみ 同型の version スコープ
  PackageOverride（2026.7.22・effectiveUntil 2027-01-24）で記録。
  実測: osv-scanner「No issues found」/ typecheck・lint・キー入力→描画・fallow 3.34.0
  すべて緑。
- **main への反映**: Dependabot の main 向け security PR は pillow 分（#85）
  しか出ておらず（他 7 パッケージのアラート/PR は非生成）、main の Security
  run 赤と 17 アラートは dev→main の反映を待つ形になるため、**§13(10-20続)
  の規程に準じ b738442 を main 側 PR へ cherry-pick**（uv.lock のみ競合 =
  dev 側採用、他ファイルはクリーン。4 点検証: osv 再走 0 / uv lock --check /
  web 整合 / 差分は lockfile+config+web のみ）。マージ後の Security run 緑で
  17 アラートの自動クローズ、pillow 9 件は SBOM 再計算でクローズされる。
- **fuzz-long 失敗（run 40013877349・10-23 dispatch）の根因**: 7 ターゲット中
  **delta_decompress のみ 39 分 40 秒で「The operation was canceled.」**
  （兄弟 6 ジョブは 3:04–3:06 で完走・crash アーティファクト 0・同一コミット
  586f3354 の前日 10-22 dispatch は 7/7 緑・concurrency の相手なし・
  timeout 360 分に対し 39 分 = 時間超過でもない）。**runner インフラ由来の
  cancellation（一過性）と分類**（前例: run #80 apt ハング・native の
  ジョブ未物化・macOS integration flake と同じクラス）。コード起因の
  証拠はゼロ（crash なら artifacts/ が出る設計）。**対処 = 失敗ジョブの
  再実行**（rerun-failed-jobs を API で実施・201。結果は次ターンで確認 —
  再実行緑なら一過性の証明、再び同型で落ちるなら delta_decompress 固有の
  深掘り〔ASan RSS 推移・コーパス・nightly ドリフト〕へ進む）。
- **教訓（セキュリティ運用）**: ① advisory の「波」は複数エコシステムに
  同時に来る — アラート数の急増はマージ作業ではなく**掲載イベント**が
  原因のことが多い（タイムスタンプで切り分ける）。② Dependabot の
  security update PR は既定ブランチのみが対象のため、**dev 側の同一
  脆弱性は version updates 便（cooldown 付き）を待たず手動 bump する**。
  ③ コミット直後のアラート増加は「修正のマージ」と「掲載のタイミング」が
  同時だと誤認されやすい — SBOM とアラートの created_at で因果を確定する。
- **事後確認（2026-11-05・API 実測でクローズ）**: ① **fuzz-long run
  40013877349 は attempt 2（rerun-failed-jobs）が delta_decompress を含め
  全 7 ターゲット success**（10-24 05:50→08:57 で完走）= runner
  cancellation 分類の正しさを実証。以後の週次（10-25 run 40229802110 /
  11-01 run 41352590212）も 7/7 緑・**fuzz-long の全 10 run が success**。
  ② Dependabot アラート = **open 0**（fixed 12 = pillow 9 + aiohttp 3）/
  code scanning = **open 0**（fixed 49 + dismissed 7〔dtolnay won't-fix〕）
  — §16 の予測「Security run 緑で 17 件・SBOM 再計算で pillow 9 件が
  自動クローズ」が**予測どおり完了**。③ lock 実測: uv.lock = pillow 13.0.0 /
  certifi 2026.10.23 / filelock 4.2.4 / setuptools 84.2.1、pnpm-lock =
  markdown-it 15.0.3 / fast-uri 3.1.9、package.json = fallow 3.35.0 —
  10-23 の advisory 波の全項目が修正版以上に到達。④ 直近 100 run の非緑は
  14 件すべて 10-31 16:07–16:08 の **concurrency cancellation**（11 PR の
  連続マージと PR クローズ掃除による supersede。最終 tip は緑）= 実失敗
  ゼロ。**したがって §16 の 2 件（アラート 26・fuzz-long 失敗）は追加修正
  不要でクローズ**（ユーザの UI 上の「26」は closed/履歴表示の可能性が高い
  — Security タブの filter を `is:open` にすると 0 件）。

---

## 17. セッション 2026-10-31 — 10-26 定期便 5 PR の審査・マージと frontend-types 型非互換の分離、minimatch accept

### 前ターン(§14)残件の確認結果(全て解消)

- fuzz-long: 週次 run(10-25, dev tip 2dcf9e4)が**全ターゲット success** = 10-24 の delta_decompress 失敗は一過性(runner cancellation 分類が正しかった)ことを証明。
- dev→main: ユーザが PR #87 でマージ済み(publish bot が native-bin 再ビルド 2dcf9e4)。main の Scheduled/Security 緑。
- code-scanning アラート 0 / Dependabot アラート 0(§14 の pillow 9 件は SBOM 再計算後に予測通り自動クローズ)。

### 10-26(月)定期便 5 PR — 審査・マージ

- **#89** sha2 0.11.0→0.11.1(/native・Cargo.lock のみ): パッチ。native フルマトリクス緑(build+size+import+integration+fuzz-smoke)。マージ ed46a94。
- **#91** modelscope-hub 0.4.5→0.4.6(uv.lock のみ): 実行時依存だが **floor(>=0.4.3)不変 → requirements.txt 手動同期は対象外**(files 実測で pyproject 無変更を確認)。マージ 6b61471。
- **#90** ruff 0.17.0→0.17.1(pyproject+uv.lock): マージ 65769c9 + 恒例の同期フォロー db6188d(ci.yml ピン/README×4 バッジ/§6)。0.17.1 をローカル導入し CI 同一スコープで check「All checks passed」/format「45 files already formatted」= パッチ版ドリフト無しを実測。
- **#88** production group: vue 3.5.43→3.5.44(フレームワーク本体パッチ)/@lucide/vue 1.55.0→1.59.0/vue-i18n 11.4.14→11.4.16。マージ f1f51ff。web/ 再ビルドは #93 系と合算で 1 回(下記)。
- **#92→#93** development group: 初回(#92, 5 更新)は #88 と lockfile 競合 → `@dependabot rebase` → close→**#93 として再生成(7 更新)**。

### #93 の verify 失敗と frontend-types 型非互換の分離(重要)

#93 の verify/**Typecheck** が失敗。根因は @comfyorg/comfyui-frontend-types **1.58 の Settings 型再設計**: 本拡張のカスタム設定キー("ModelManager.UI.CardSize" 等)が `keyof Settings` に代入不能(src/hooks/config.ts・collections.ts・autoCompress.ts・App.vue・DialogCreateTask.vue で 10+ 件)。**>=1.58 の採用には src/ 側の型移行が別途必要**。グループ PR は全か無かのため:

1. **#93 をクローズ**(理由コメント付き)。
2. **dependabot.yml に ignore 追加**(b9db5c6): `@comfyorg/comfyui-frontend-types versions: [">= 1.58"]` — 毎週のグループ PR が同理由で失敗し続けるのを防ぐ。**main マージ後に有効化**(dependabot.yml は既定ブランチ基準)。
3. **互換 6 点を手動バンプ**(63bb218): dependency-cruiser 18.7.0 / eslint 10.13.0 / fallow 3.35.0 / postcss 8.5.31 / typescript-eslint 8.72.0 / vite 8.3.5(公開日 7 日+ を全数確認 = cooldown 自己適用)。#88 と合算で web/ を 1 回だけ再ビルド: バンドル **961.37→921.37 kB(gzip 289.97→276.82)** — lucide 1.59 系のツリーシェイク改善+vite 8.3.5 最適化と推定。ローカル全ゲート緑(lint/typecheck/stylelint/fallow dead+dupes/format/build/キー入力→描画 passed・keystrokeP95 2.86ms・rowsIdentical・証跡 JSON 非破壊/depcruise 18.7.0 は Node 22 で 139 modules・418 deps・違反 0)。
4. **残作業(次セッション or ユーザ)**: frontend-types 1.59.x への型移行(src/types/global.d.ts の augmentation を新 Settings 型へ合わせ、hooks/App.vue の呼び出しを移行)→ 完了後に ignore 削除 → Dependabot に再提案させる。移行は機能変更を伴わない型レベルの作業と推定されるが、frontend-types 1.58 の型差分を読んでから着手すること(推測での移行は禁止)。

### minimatch CVE-2026-118764 — accept 判断(cba3a93)

マージ後 dev の osv-full が赤化。新規 advisory: minimatch 10.2.6(**既存の推移的 dev 依存** — 今回の PR 群が持ち込んだものではない)に GHSA-g3hv-75wg-m249(MEDIUM・CVSS4 は **VA:L のみ**): optimizationLevel>=2 で攻撃者制御の glob パターンが firstPhasePreProcess() で globParts 増幅 DoS。修正は **11.0.1(MAJOR)のみ**で、ツリー内 5 箇所 の親(@eslint/config-array 0.23.5 は ^10.2.4 要求 = 最新でも未対応)が全て ^10 宣言 = **in-range 修正が存在しない**。
**accept 決定**(braces 前例と同型・根拠を osv-scanner.toml に明記): dev 専用チェーン(eslint/dependency-cruiser/fallow)・出荷バンドル非含有(grep 実測)・本プロジェクトの glob パターンは全てリポジトリ所有設定で攻撃者入力にならない・major 強制 override は lint/依存グラフゲートの沈黙的意味変化リスクの方が大きい。`ignoreUntil = 2026-12-15`(短め)+再レビュートリガー(親の minimatch>=11.0.1 採用/期限/パターン入力の攻撃者制御化)。
**併せて braces ignore(GHSA-vfj7-8cjw-p6xm)を削除**: lock 進化で unused 化(osv-scanner が「unused ignores」警告)。再発時はゲートが捕まえる fail-safe 方向の掃除。→ 修正後スキャン「No issues found」。

### 環境メモ(追記)

- dependency-cruiser の bin 実体は `node_modules/dependency-cruiser/bin/dependency-cruiser.mjs`(**dependency-cruise.mjs ではない** — 1 文字違いで MODULE_NOT_FOUND)。`node_modules/.bin/depcruise` はシェルシムなので node に直接食わせない。Node 22 は公式 tarball を /tmp 展開で運用(§2.2 の既定手順)。

### 監視リスト更新

- **frontend-types 型移行**(上記残作業)— 完了まで dev の frontend-types は 1.57.3 固定。
- **minimatch ignore 期限 2026-12-15** — 期限前に親チェーンの minimatch 11 採用有無を再確認。
- 次回 dev→main マージ時: dependabot ignore(b9db5c6)の有効化 + sha2 0.11.1 を含む native-bin の publish 再ビルド。
- 既存: UV_MALWARE_CHECK の native.yml 展開 / uv audit 昇格 / osv ignore 期限(2027-01-07 httpx2 系・2027-01-24 certifi)/ zizmor cache-poisoning ignore の再評価(次回リリース時)。

## 18. セッション 2026-10-31（後半）— 定期便 11 PR 全マージ、frontend-types「空パッケージ」実測による移行タスクの再スコープ、UV_MALWARE_CHECK の native.yml 展開

### 前提（このセッション開始時の状態）

- ユーザが dev→main を PR #94 でマージ済み（3743195）+ publish bot の native-bin 再ビルド（0e44bd7）。
  これで **dependabot の frontend-types ignore（b9db5c6）が既定ブランチ基準で有効化**された。
- code-scanning アラート 0 / Dependabot アラート 0（API 実測）。

### 定期便 11 PR（#95–#105）— 審査・全マージ（リベース不要・全 3-way クリーン）

マージ順: #96(pnpm)→#103(zizmor-action)→uv 系 #95→#98→#97→cargo 系 #100→#101→#104→actions 系 #99→#102→#105。
lockfile 系は「異なるパッケージのエントリは異なる行」のため競合せず、11 本全て squash マージ一発
（8088b5c/1e01246/094590d/1c2fc90/dedea35/73daeb8/3cec127/541c3d9/fc8cef4/f559bb9/577a5e7）。

- **CI**: 全 PR 23 success + 3 skipped。
- **cooldown 全数検証**（公開日実測、全て ≥7 日）: hf-hub 2.3.0=10-23 / ruff 0.17.2=10-22 /
  modelscope-hub 0.5.0=10-24 / lucide 1.61.0=10-21 / es-toolkit 1.53.0=10-24 / zenwebp 0.4.6=10-24 /
  memmap2 0.9.12=10-21 / crc32fast 1.5.3=10-20 / setup-python v7.1.0=10-22 / rust-cache v2.9.3=10-20 /
  zizmor-action v0.8.0=10-23 / setup-uv v10.3.2=10-22。
- **actions 4 本の SHA↔tag 一致を API dereference で実測**: 6d4fd22=v7.1.0 / d1527c8=v2.9.3 /
  53290ba=v0.8.0 / 07a047e=v10.3.2（ref-version-mismatch の手動Equivalent検証）。
- **zizmor-action v0.8.0 の結合検証**（§11 の教訓の再実測）: v0.8.0 ツリーに
  `support/locks/zizmor-1.31.1.txt` が存在 = ピン 1.31.1 は known-versions 検証を通過する。
  変更点は prerelease 対応の追加のみ（既定挙動不変）。
- **#95 huggingface-hub 2.3.0**（uv.lock のみ = 手動同期の対象外）: リリースノート実読 =
  HfFileSystem live_follow/並列 listing/upload_attachment の追加系。本拡張の使用面
  （hf_hub_download / HfApi）は無変更。
- **#98 modelscope-hub 0.5.0**（0.x minor・uv.lock のみ）: v0.4.6↔v0.5.0 の
  `download_file`/`list_repos`/`ProgressCallback` シグネチャを GitHub raw で直接比較 —
  download_file は private 引数 `_cancel_event` が「追加」されただけ = 後方互換。修正群
  （SHA-256 事前検証・Range 破損防護・416 recovery）は本拡張の expected_sha256 使用を強化する方向。
- **#100 zenwebp 0.4.6**: 0.4.5 yank 上のバグ修正リリース — demuxer の panic/hang 修正
  （36,051 fuzz クラッシュ入力の replay clean）・lossless エンコーダ破損修正・decode limits 執行。
  znn-codec がラップし fuzz-long が webp_decode を撃つ本プロジェクトでは価値の高い更新。
- **#96 production group**（@lucide/vue 1.61.0 + es-toolkit 1.53.0）: 両方 additive minor
  （es-toolkit リリースノート実読 = 追加 API + 型修正のみ）。**web/ 再ビルド 788a663**
  （manager.js 921.42 kB / gzip 276.84 kB、bundle 更新を diff で確認）。
- **#97 ruff 0.17.2**: マージ dedea35 + 恒例同期 **5503480**（ci.yml ピン/README×4 バッジ/§6）。
  0.17.2 をローカル導入し CI 同一スコープで check「All checks passed」/ format「45 files
  already formatted」= パッチドリフト無しを実測。`uv lock --check` 緑（61 packages・CPython 3.15.2）。

### frontend-types — §17 残作業「1.58+ 型移行」の前提が実測で覆った（再スコープ）

§17 の規程どおり「型差分を読んでから」着手し、以下を全て一次実測（tarball 直接 DL・GitHub raw・API）:

1. **≤1.58.0 の全 tarball は空パッケージ**: LICENSE + package.json のみ（~12.5 kB）。package.json の
   `types: ./index.d.ts` が指すファイルが存在しない。実測対象: 1.50.0 / 1.54.9 / 1.55.18 /
   1.57.0 / 1.57.1 / 1.57.3 / 1.57.6 / 1.58.0 — 全て NONE。実型の index.d.ts（~518–548 kB）は
   **1.58.1 / 1.59.1 / 1.60.0 のみ**。→ 本プロジェクトは公式型を一度も消費しておらず、
   global.d.ts の frontend-types import は常に未解決だった（`tsc --traceResolution` 実測:
   「was not resolved」）。TS2307 にならなかったのは global.d.ts 自体が .d.ts で
   `skipLibCheck: true` が宣言ファイル内のエラーを握り潰すため（vue-tsc は exit 0）。
2. **1.59+/1.60 の `Settings` は閉じた type alias**（~160 リテラルキー・index signature 無し・
   declaration merging 不能）→ カスタム "ModelManager.*" キーは `keyof Settings` を原理的に満たせない
   （PR #93=1.59.1 の 10+ エラーの根因）。しかも addSetting の deprecation ドキュメント自身の例
   （`id: 'My.Setting'`）が自前型を通らない = **上流の型設計が拡張ユースケースと矛盾**。
3. **公式エスケープハッチは 1.57 ランタイムに既に存在**: `app.extensionManager.setting.get/set` は
   string ベース（v1.57.6 の src/types/extensionTypes.ts に「Custom extensions declare settings
   outside the generated schema」コメント付きで実在）。1.60 d.ts の ExtensionManager 成員は
   v1.57.6 ソースに全て存在（renderMarkdownToHtml 含む・差分実測）。
4. **≥1.58 の d.ts は未宣言依存へ import**（@comfyorg/object-info-parser / ingest-types /
   account-core / billing-contract / vue-component-type-helpers）→ 追加 devDep 無しでは
   ComfyNodeDef 等が any に劣化（skipLibCheck で不可視）。
5. **チャネル現実**: npm `latest` = 1.57.6、ComfyUI stable v0.43.0 の requirements は
   `comfyui-frontend-package==1.57.4`、master は `==1.57.6` = **ユーザのランタイムは 1.57.x**。
   上流は publish パイプラインを修正中（issue #12236 open・PR #20164 merged・PR #22490 open）。

**決定**: 移行は実施せず、**整合チャネル 1.57.x に留まり 1.57.6 へ更新**。≥1.58 ignore は維持し、
根拠コメントを上記実測で全面改訂（推測で移行すると「型チェックが通るのにランタイムで壊れる」
方向のリスクを負う — 1.58+ 型は stable ランタイムに無い API を記述するため）。
**移行トリガー**（いずれか発火時に再評価）: (アップロード hash の native 化) ComfyUI stable が frontend ≥1.58 を同梱 /
(Node 26) npm latest が ≥1.58 に転換 / (Ruff) 上流が 1.57 線に型を復活 or Settings に拡張ポイントを
追加（interface 化・index signature・augmentation 機構）/ (uv) frontend-types のセキュリティ必要。
**移行ドラフト**（着手時の起点）: get/set 呼び出しを `app.extensionManager.setting.get<T>/set` へ
（1.57.x ランタイム互換は実測済み）; addSetting の移行先（registerExtension の settings フィールド）は
**1.57.x ランタイムでの消費有無が未検証 = 着手時に最初に検証**; ComfyNodeDef の実型には
object-info-parser devDep の追加が必要。

**バンプ実装**: `pnpm add -D @comfyorg/comfyui-frontend-types@1.57.6` — peer 解決（vue 3.5.44 /
zod 4.6.7）不変、lockfile diff は version+integrity のみ。1.57.3↔1.57.6 の型定義は
「両方空」で差分ゼロ → vue-tsc 緑・**バンドル byte-identical（cmp 実測）** = web/ 変更不要。
`minimumReleaseAgeExclude` の stale エントリ（1.57.3）を削除し機構をコメント化: pnpm 12 の既定
`minimumReleaseAge` は **1440 分（1 日）**（公式ドキュメント確認）で、1.57.6 は公開 4 日経過 =
既定ポリシーを素通り（「Lockfile passes supply-chain policies (491 entries)」の**再検証**で実測）。
exclude は「公開 24 h 以内の版をセキュリティ都合で即日入れる」場合のみ必要（前例 b738442:
1.57.3 は公開 ~10 h 後インストール）。

### UV_MALWARE_CHECK の native.yml 展開（監視項目 — 期限到来）

ci.yml への 2026-10-07 導入（630e6bd）から **24 日 clean**（≥2 週の展開条件を満たす）→
native.yml の 8 つの `uv pip install` ステップへ `UV_MALWARE_CHECK: "1"` を展開
（cross toolchain ×2 / loader regression / maturin ×2 / python test deps / torch cross-check /
zipnn 公式相互運用ゲート）。先頭ブロックに完全な rollback 規程コメント、他 7 箇所は参照 1 行。
**zizmor ignore 行番号を規程どおり更新**（env 挿入で native.yml が +25 行シフト;
cache-poisoning 11 件のうち 483→496 / 496→509 / 597→612 / 610→625 / 844→861 / 992→1015 /
1086→1109 / 1098→1121、136/285/299 は不変）。更新前の `zizmor --offline` 再実行で 7 件が
新行番号に再出現 = **文書化された fail-safe 挙動の実演**（正当性 unchanged を確認して更新）。
展開後: zizmor offline 緑「No findings（13 ignored）」、actionlint v1.7.12 緑。
native.yml 初回 run の緑をこのプッシュで確認すること（失敗/stall なら同一セッションで除去）。

### ゲート実測サマリ（このセッション）

uv lock --check 緑 / ruff 0.17.2 check+format 緑 / vue-tsc 緑 / vite build 5.31 s /
キー入力→描画 PASS（keystroke p95 **3.14 ms** ≤ 16 ms・rowsAreIdentical・tensorTreeParity true・
証跡は `--json-out /tmp/front_render_20261031.json` で非汚染）/ zizmor 1.31.1 offline 緑 /
osv-scanner **2.7.0**（security.yml の action pin と一致）4 lockfile「No issues found」
（3 filter 適用: RUSTSEC-2025-0141 / RUSTSEC-2024-0436 / GHSA-g3hv-75wg-m249）/
actionlint 全 5 ワークフロー緑。

### 監視リスト更新（§17 を override）

- **frontend-types**: 「1.57.3 固定」→「**1.57.6・トリガー待ち**」に状態変更（上記ツールチェーン整備）。
  dev のピンは npm latest と ComfyUI master pin の両方に整合。
- **UV_MALWARE_CHECK**: 展開完了。ci.yml+native.yml の両方で観察継続（rollback 規程は同一）。
- 変更なし: minimatch ignore 期限 2026-12-15 / osv ignore 期限（httpx2 系 2027-01-07・
  certifi 2027-01-24）/ uv audit 昇格（preview 継続中のため観察のまま）/ zizmor
  cache-poisoning ignore の再評価（次回 zizmor リリース時）。
- 次回 dev→main マージ時（ユーザ）: dependabot ignore コメント改訂 + UV_MALWARE_CHECK 展開 +
  frontend-types 1.57.6 + 定期便 11 本が main へ入る（native-bin publish 再ビルド対象は
  Cargo.lock 3 件: zenwebp 0.4.6 / memmap2 0.9.12 / crc32fast 1.5.3）。

## 19. セッション 2026-11-05 — 全文書の精読、dev tip 全緑の再確認、計画文書の不在、Axum/utoipa の実測プローブ

### 精読した文書（全文）

`README.md`（1,094 行）・`Agent/MEMO.md`（§1–§18）・`Agent/environment-report.md`（§1–§11）・
`docs/BENCH.md`（1,320 行）。以下に記す数値・規程はすべて上記の記載を一次情報として引用し、
新たな推測は行っていない。

### dev tip の状態（2026-11-05、GitHub API 実測）

dev tip = **`d0945e0`**（push 2026-10-31 16:51Z / PR #106 17:09Z）。`d0945e0` 以降 dev への
push は無く、2026-11-02 に動いたのは Dependabot のブランチのみ。

| ワークフロー  | 直近 run（dev）                    | 結果                                                                                                                              |
| ------------- | ---------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| CI            | #451（push）/ #452（pull_request） | success / success                                                                                                                 |
| native        | #367（push）/ #368（pull_request） | **18 ジョブ = 16 success + 2 skipped**（`pgo-measure` は dispatch 限定、`publish-native-bin` は main 限定 = 設計どおり）/ success |
| Security      | #135 / #136                        | success / success                                                                                                                 |
| cache-cleanup | #80                                | success                                                                                                                           |
| fuzz-long     | #15（main・schedule 2026-11-01）   | success（週次 7 ターゲット）                                                                                                      |

- native #367 の 16 success の内訳: build ×3・native-test ×3・abi3-import ×4・
  integration ×4（`linux-x86_64` / `linux-x86_64t` × 3.15t / windows / macOS）・size-budget・fuzz-smoke。
- アラート: **code-scanning 0 件 / Dependabot 0 件**（API 実測）。
- 未マージの Dependabot 定期便 3 件（#107 notify 8.2.1 / #108 pytest-asyncio 1.4.1 /
  #109 fallow 3.36.0）はいずれも check-runs 26 = **23 success + 3 skipped** で緑。
- 「run 2 / 全 5 ターゲット」に一致する run は**このリポジトリに存在しない**（dev の最終 push は
  2026-10-31）。「5 ターゲット」に一致する既存記録は BENCH §5 / KPI プリビルト配布 の **初回計測のネイティブ
  成果物（4 プラットフォーム 5 ターゲット）**のみ。

### 計画文書（Plan.md）の所在 — ツリーに存在しない

> **2026-11-05（同日 第 2 セッション）追記**: 本節の記録は当時の実測です。
> 同日、ユーザ指示により**作業規程文書として** [`Plan.md`](Plan.md)
> （最適化計測計画文書）を新設しました。完了済みの実装計画 4 つは引き続き
> git 履歴のみに保存されています。

- `git log --all --diff-filter=AD -- '*Plan*'` の最終は **`148f3ba`（配布/CI 計画文書 削除・全工程完了）**。
  以降 Plan*.md を追加したコミットは 0 件で、`dev`・`main`・Dependabot 8 ブランチのいずれにも無い。
- 過去計画の デルタ圧縮（ + バッチプリミティブ）は **2026-09-25 に完了済み**で、証跡は
  BENCH §8 にある（§5.1 のとおり Plan.md は既に削除済み）。よって「safetensors パイプラインとデルタ圧縮」は
  **新規の計画文書**を指すと判断されるが、その本文が無い状態では実装内容を確定できない。
  **推測による計画の再構成はしない**（§1.2 の一次ソース主義に反するため）→ デルタ圧縮 は保留。

### Axum / utoipa の導入可否 — 実測プローブ（2026-11-05、本サンドボックス）

方法: `native/Cargo.toml` の release プロファイルと同一（`panic="unwind"`・`lto="fat"`・
`codegen-units=1`・`opt-level=3`・`strip=true`）、`crate-type=["cdylib"]`、pyo3 0.29.2
（`extension-module` + `abi3-py312`）。サイズは strip 後の `.so` 実測、クレート数は
`cargo tree -e normal` の一意クレート数。各プローブは 1 ルート以上を実際に構築し、
サーバ系は **ephemeral port で listen させて** DCE による過小評価を避けた。

| プローブ         | 内容                                                                                                      | サイズ                       | クレート |
| ---------------- | --------------------------------------------------------------------------------------------------------- | ---------------------------- | -------- |
| p-pyo3           | pyo3 abi3 のみ（基準）                                                                                    | 321,640 B（0.31 MiB）        | 12       |
| p-mmc-utoipa     | pyo3 + utoipa（`components.schemas` のみの文書を出力）                                                    | 514,656 B（**+0.18 MiB**）   | 24       |
| p-mmc-axum-live  | pyo3 + axum 0.8 + tokio + utoipa + tower-http（fs/trace/gzip/cors/limit）・5 ルート + 静的配信、実 listen | 1,656,016 B（**+1.27 MiB**） | 87       |
| p-axum-utoipa-ui | utoipa-swagger-ui 10（Swagger UI 資産の埋め込み）                                                         | 5,304,616 B（5.06 MiB）      | 62       |
| p-reqwest        | reqwest 0.13.5（既定 features = rustls 系）                                                               | 4,434,184 B（4.23 MiB）      | 96       |

- reqwest の実測は §4.3 の記録（最小プローブ cdylib 4.9 MB・167 crates）と同オーダーで、
  当時の測定手順が再現することを確認した（バージョン差・feature 差の範囲）。
- **サーバ側スタックそのものは安い**（+1.27 MiB）。ただし現行 linux-x86_64 の PGO 成果物は
  4,122,976 B（BENCH §13.3）なので、単純加算で **≈5.46 MB > 本別ゲート 5,242,880 B**、
  8 本合計も 34.98 MiB → **≈45 MiB で 40 MB 目安を超過**する。Python 側ハンドラを置き換えても
  Python コードはバイナリに入らないため、この増分は相殺されない。Swagger UI の同梱（5.06 MiB）は
  単体で予算を超える。
- **アーキテクチャ面（ComfyUI master `server.py` を一次確認）**: 独自ノードのルートは
  `PromptServer.instance.routes`（aiohttp `RouteTableDef`）に登録され、
  `self.app.add_routes(self.routes)` で**単一の aiohttp app** に合流する。同 app は
  origin/Host 検査（`create_origin_only_middleware` = cross-site 403）・CORS・offline CSP・
  `compress_body`・`client_max_size`（アップロード上限）・TLS（`--tls-keyfile/--tls-certfile` の
  `ssl_ctx.load_cert_chain`）・`web.TCPSite` の listen アドレスを担う。別ポートの Axum は
  これらを全て迂回するか二重実装になり、フロントは ComfyUI と同一 origin から配信される。
- 以上の実測に基づく判断の要旨（詳細はチャットで回答済み）: transport（aiohttp）は維持し、
  **utoipa をスキーマの正**として `components.schemas` 文書を mm_core から供給、paths は Python 側で
  合成して `/model-manager/openapi.json` として配信、ルート表との一致は CI の parity ゲートで
  機械固定する形が、サイズ・セキュリティ・配布哲学のいずれとも衝突しない。

## 20. セッション 2026-11-05（第 2）— GitHub Actions 確認・ファイル整理・cargo 作業規程の文書化・文書整合

### セッション冒頭の状態ずれと復旧（重要）

- 本サンドボックスのワークスペースは **dtype 拡張 完了時点（`971f072`）のスナップショット**
  で、`.git` も存在しませんでした。一方リモート `dev` は **`c8eb8ce`**
  （v0.4.0・プリビルト配布 完了・§19 まで記録済み）まで進行していました。
- `971f072` が現 `dev` の**祖先**であることを `git merge-base --is-ancestor` で
  確認（作業の損失なし）→ リモートから**再 clone して dev に同期**し、旧スナップショットと
  旧作業メモ（ワークスペース外）を削除しました。以後の作業は最新 dev に対して実施しています。
- このサンドボックスの実測スペックは **16 vCPU / RAM 64 GiB / Debian 13.6 /
  Python 3.12.13 / Node 22.22.2**（§2.1 の記録と異なるため注記を追記）。

### GitHub Actions 確認（ユーザ要求・API + ジョブ単位で実測）

**dev tip `c8eb8ce` に対する run は全て成功**:

| ワークフロー | run          | 結果（jobs API）                                                                                                  |
| ------------ | ------------ | ----------------------------------------------------------------------------------------------------------------- |
| CI           | #457（push） | **success**（verify）                                                                                             |
| native       | #373（push） | **total 18 = 16 success + 2 skipped**（skip = `pgo-measure`［dispatch 限定］・`publish-native-bin`［main 限定］） |
| Security     | #142（push） | **total 4 = 3 success + 1 skipped**（skip = `osv-pr`［PR 時のみ］）                                               |

- native #373 の success 16 の内訳: native-test ×3 OS・native-build ×3・abi3-import ×4
  （3.12 / 3.14 / 3.15 + 3.15t）・integration ×4（linux / linux-t / windows / macOS）・
  size-budget・fuzz-smoke。
- **main tip `46c3019`** 側の定期 run も緑: **fuzz-long #15**（週次・7 ターゲット ×
  約 3 h 全 success — `zn_header` / `webp_decode` / `st_parse` / `codec_decompress` /
  `huf_decompress` / `blob_decompress` / `delta_decompress`）・Security #141（schedule）・
  cache-cleanup #81・Push on main #45。

### ファイル・フォルダ整理（誤削除防止のため実測で確認）

- **ツリーは既に整備済み**であることを複数の独立手段で確認:
  `git status` クリーン（untracked / ignored 0）・`*.bak|orig|tmp|log|pyc|DS_Store|core`
  等 0 件・空ディレクトリ 0・**ローカルリンク切れ 0**・i18n 4 言語パリティ
  （en/ja/zh-CN/zh-TW 各 372 キー・used-but-undefined 0）・`assets/` 全 8 点が
  参照あり（`/model-manager/assets/{name}.svg` の whitelist 経由）・
  `fallow dupes` 0・scripts / docs の参照ゼロファイルなし。
- 唯一の実指摘 = **`pnpm fallow:dead` の警告 5 件**（private type leak 4 +
  unused type 1）→ 修正:
  `ModelFolder` / `HfUploadPhase` / `ConfirmOptions` / `SelectionKind` を export、
  内部専用の `TreeNode` は private 化 → **`fallow:dead` = 「No issues found」**。
- ワークスペース外の残骸（旧スナップショット・旧メモ）を削除。

### cargo 使用最適化の文書化（Plan.md 新設）

- **`Agent/Plan.md`（最適化計測計画文書）** を新設（living document）:
  ① cargo 使用の最適化（`check` 常用 / `test` は必要なときだけ / clippy・rustfmt は
  品質向上に活用 / `build` は最終確認のみ）と**コマンド早見表**、
  ② **`tests/` によるテスト管理**（単体 = インライン `#[cfg(test)]`、統合 =
  `native/crates/znn-codec/tests/`、敵対的 = `fuzz/`、Python = `tests/`）、
  ③ 環境ごとの注意（セッションでスペックが変わる）、
  ④ push 前チェックリスト（軽い→重い）、⑤ 文書体系、⑥ 現状の基準値。
- 記載コマンドは**本セッションで実走して検証**: `cargo check --workspace --all-targets`
  **15.23 s** / `cargo fmt --all -- --check` OK / `cargo clippy --workspace --all-targets
--all-features -- -D warnings` **1.81 s** / `cargo test -p znn-codec` **206 + 統合 4** /
  `cargo test -p mm-core --no-default-features` **5**。
- MEMO 側の同期: §1.2 の cargo 方針を Plan.md §1 参照へ拡張・冒頭に現行規程文書の
  所在を追記・§19 の「Plan.md 不在」記録に再作成の注記。

### 文書整合（記入漏れの解消）

- **MEMO の節番号重複を解消**: `## 12` と `## 13` が 2 回ずつ出現していたため、
  10-08（昼/夕）を 12/13 に据え置き、以降を **14（10-13）/ 15（10-20）/ 16（10-24）/
  17（10-31）/ 18（10-31 後半）/ 19（11-05）** へ繰り上げ、`## §N` 記法も統一。
  内部参照（§15 → §17 ×3・`§1–§16` → `§1–§18`）と
  **`.github/dependabot.yml` の `§16` → `§18`（2 箇所）を同一コミットで同期**。
- **`docs/BENCH.md` の節番号重複を解消**: `## 6` が 2 回（初回計測の観察 / znn-codec）→
  初回計測 側を **`### 5.1 観察と結論`** に降格し、§5 の題名を「初回計測の成果物と総括」へ。
  §6 以降の番号（§6–§13）は不変（`§6.3` / `§6.4` 等の既存参照に影響なし —
  参照ゼロを grep で確認）。
- **README 4 言語**の "Further reading" に `Agent/Plan.md`（作業規程）と
  `Agent/MEMO.md`（開発記録）を追加。
- MEMO §2.1 に**セッションごとのスペック変動**の実測注記を追加。

### 検証（本セッション実測・全緑）

- Rust: `cargo check --workspace --all-targets` ✓ / fmt ✓ / clippy `-D warnings` ✓ /
  `cargo test -p znn-codec` **206 + 4** ✓ / mm-core **5** ✓
- Python: **pytest 225 passed**（native 成果物 + torch あり）/
  **90 passed + 135 skipped**（成果物なし = 設計どおりの skip）/ ruff 45 files ✓ /
  mypy 16 files ✓
- フロントエンド: typecheck ✓ / eslint ✓ / stylelint ✓ / dependency-cruiser ✓ /
  `fallow:dead` **No issues found** ✓ / `fallow:dupes` 0 ✓ / prettier format:check ✓ /
  `pnpm build` ✓（バンドル内容は型のみの変更のため不変 — `web/version.yaml` の
  ビルド時刻差分は破棄）
- 文書: リンク切れ 0・prettier 準拠・節番号の重複 0（MEMO / BENCH）

### 運営メモ（次セッション向け）

- 本セッションの push 構成: fix(ui)（fallow 警告 5 件の解消）→ docs（Plan.md 新設 +
  MEMO/BENCH/README 整合）。**コードの挙動は不変**（TS の型注釈のみ）ため、
  fuzz 表面・Rust 成果物は無変更 = fuzz-long の再ディスパッチ不要（週次と既存 run が担保）。
- プロジェクト全体の残件は §7 に記載したとおり、2026-11-27 のユーザー回答により
  全件完了（または対象外として close）済み。

## 21. セッション 2026-11-27/28 — Windows ARM64 配布・表記整合計画の実行と、最適化プローブの採否決定

> 対象 = `Agent/Plan.md`「Windows ARM64 配布・表記整合・残件完全クローズ計画書」。
> 作業 1（Windows ARM64 専用バイナリの配布）・作業 2（README 冒頭タグの表記修正）・
> 作業 4（残留する内部計画・内部表記の除去）・作業 5 は本セッション前段で完了・push 済み
> （個別の commit は git log を参照。採否を伴う計測の記録は本節と BENCH §14 に集約）。
> 本節は作業 3（optimization-probe）の関係者向け要約。**詳細・生データ・再評価条件の
> 正は `docs/BENCH.md` §14**。

### 一時ワークフロー `optimization-probe.yml` — 採否決定後に dev から削除済み

- 証跡 run（workflow_dispatch、ref=dev）: `46125394184`（初回・途中 cancelled）→
  `46125762011`（`245f9a7`）→ `46128155030`（`3d7c5aa`、thin LTO アーム追加）→
  `46129914155`（`39c46a1`、target-feature アーム追加）。push 起因の run は全アーム skip。
  BLOCKED の 3 job（windows-arm64 GIL / windows-arm64t FT / macos-arm64 PGO）は
  4 run 連続で同一失敗を再現 = 環境起因でなく toolchain/upstream 起因の決定的ブロッカー。

### 採否（1 行サマリ）

- **採用: なし**。出荷構成（fat LTO + codegen-units=1 + runtime ISA detection +
  PGO = linux-x86_64 / windows-x86_64、非 PGO = aarch64 / universal2 macOS）は不変。
- **不採用**: linux-aarch64 PGO（scan 単独 +3.35 %、他 3 workload はパリティ）/
  linux-x86_64 abi3t（free-threaded）PGO（compress **−9.8 % 退行**、scan +3.6 % では相殺不能）/
  target-cpu x86-64-v2（scan −6.2 %）/ x86-64-v3（パリティ、±0.3 %）/
  target-feature `+sha,+sse4.2`（SHA-256 対照 hash 0.9962 = 利得なし。decompress +5.3 % は
  両側各 2/5 round が二峰性外れ値で中央値不安定。sha_ni 非搭載 CPU への違法命令リスクもあり
  baseline には使えない）/ thin LTO（fat と size 同一 4,153,024 B・全 workload < 3 %。
  build wall time 57 s → 52 s のみ。fat LTO 維持の規程に該当）。
- **保留（BLOCKED、4 run 連続再現）**: Windows ARM64 GIL PGO と Windows ARM64 FT（abi3t）PGO —
  `rustc`（aarch64-pc-windows-msvc, stable）が `magetypes v0.9.29` コンパイル中に
  `STATUS_ACCESS_VIOLATION`（0xc0000005）。macOS arm64-only PGO — train 完走するが
  profile flush が `LLVM Profile Error: Runtime and instrumentation version mismatch :
expected 11, but get 10` で失敗し profraw 0 件 → `llvm-profdata merge` が input なし。
  いずれも upstream 修正待ち。universal2 非 PGO（§13.4）は維持。
- **未測定として明示**: x86-64-v4（avx512f なしの runner。run `46129914155` の runner では
  avx512f があったが v4 計測は未実施）/ macOS free-threaded PGO / Windows x64 の PGO 再検証
  （恒久 native.yml の `maturin --pgo` は常時緑で出荷済みだが、probe での性能再計測は未実施）。
- 絶対値の改変なし・`scripts/bench/results/` は非汚染（計測 JSON は artifact 内に保持、
  期限 1 日。必要なら BENCH §14 の手順から再現）。

### 恒久 CI の修正（本セッション、計測と併行）

- probe 用 commit（いずれも dev、評価後にワークフロー削除）: `245f9a7`（aarch64.whl 名称ズレ修正
  = glob を `arm64.whl` に）、`3d7c5aa`（thin-LTO アーム追加）、`39c46a1`（target-feature アーム追加）。
- **clippy `doc_markdown` 修正**（commit `fd94a04`）: `mm-core` / `znn-codec` の doc コメント中の
  裸トークン `ASan` をバッククォート化（rust-clippy 1.100.0、`-D warnings` 下で
  native-test ×4 が失敗していた）。→ run `46128116843`（head `3d7c5aa`）で native-test ×4 を
  含む全 job が success（`46125712945` の失敗から復帰）を確認済み。
- 一時ワークフローは削除コミットで dev から除去（作業 3 §5.6-1）。

## 22. セッション 2026-12-02 — Windows ARM64 配布（現行 Plan）の厳密精査: CI 赤 1 件・検証器の空振り 2 件を修正

> 対象 = `Agent/Plan.md`（Windows ARM64 配布・表記整合・残件完全クローズ計画書）の
> **実装そのもの**の再精査。誤修正を避けるため、各指摘は「一次証跡（実ファイル・
> GitHub Actions API・実測ログ）→ 原因 → 最小差分」の順で確定させた。
> dev tip = `2a173c4`（本セッション開始時）。

### 起点: dev tip の native workflow は赤だった

GitHub Actions API 実測（`/actions/runs?branch=dev`）:

| run           | head      | native                                      | CI      | Security |
| ------------- | --------- | ------------------------------------------- | ------- | -------- |
| `46478278751` | `2a173c4` | **failure**                                 | success | success  |
| `46456119829` | `ae4d387` | failure（別件・後述）                       | success | success  |
| `46445656066` | `695ab82` | success（native/README に記録済みの緑 run） | success | success  |

`46478278751` の失敗は native-test ×4（ubuntu / windows-latest /
windows-11-vs2026-arm / macos-latest）の **cargo clippy** のみ。
`native-build-*` / `abi3-import*` / `size-budget` / `integration` は全て緑で、
**ARM64 のビルド・import・統合は実 runner で成立していた**（配布経路そのものは健全）。

### 修正 1（ブロッカー）: znn-codec が workspace lints を継承して clippy が全滅

- 原因: `2a173c4` が `native/crates/znn-codec/Cargo.toml` に `[lints] workspace = true`
  を追加していた（commit message は Git Bash / ABI 断言の話のみで言及なし）。
  workspace 方針は `clippy::pedantic = warn` + CI の `-D warnings` なので、
  この 1 行で format core の pedantic 指摘 **449（lib）+ 625（lib-test）= 631 件**が
  一斉に error 化した（rustc 1.100.1 で実測）。
- 判断: format core の pedantic 採用は 600 件超の修正を伴う独立作業であり、
  本セッションの範囲外。`1d037f1` 時点の状態（`[lints]` なし）へ戻し、
  **同じ事故を繰り返さないための NOTE を Cargo.toml に残した**
  （unsafe 規律は `src/lib.rs` の `#![deny(unsafe_code)]` が独立に担保している旨も明記）。
- 検証: rustc 1.100.1（CI と同一）+ `cargo clippy --workspace --all-targets
--all-features -- -D warnings` = 0 件、`cargo fmt --all -- --check` = 緑、
  `cargo test --workspace --exclude mm-core` = 緑。

### 修正 2（検証器の空振り・本命）: abi3t の Python DLL 検査が一切走っていなかった

`scripts/verify_native_binary.py` の PE 検査は `python3\d*\.dll` で DLL 名を走査して
いたが、**abi3t（PEP 803）の Windows フォワーダーは `python3t.dll`** であり
（CPython `Python/dynload_win.c` の `_Py_CheckPython3t` が先読みする名前）、
この regex は `t` 付き名称を 1 つも拾えない。結果:

1. 実バイナリ `native/native-bin/windows-x86_64t/mm_core.pyd` は
   `python3t.dll` を import しているのに、検証器のレポートは
   `python_dll_imports: []`（＝空）で **合格**していた。
2. したがって「バージョン付き Python DLL 参照は fail」という規則は
   abi3t 成果物（`windows-x86_64t` / 新規 `windows-arm64t`）で**常に空振り**。
   `python315t.dll` を引いていても検出できなかった。

- 修正: 走査 regex を `python3[a-z0-9_]*\.dll` へ広げ、許容名を **flavour 依存**
  （abi3 → `python3.dll` / abi3t → `python3t.dll`）にした。レポートに
  `allowed_forwarder` を追加。実 artifact 2 本で「期待名を実際に検出している」
  ことを pytest で固定（`windows-arm64` / `windows-arm64t` は main 公開後に自動で
  同じ検査に入る）。
- 副次効果: 逆方向の誤ステージ（abi3 バイナリを `<tag>t` に置く）も検出できる。

### 修正 3（検証器の空振り・その 2）: 未知 tag / format 違いが「合格」していた

`check_elf` は Linux 以外の tag で `expected = None` になり e_machine 比較を丸ごと
スキップ、`check_macho` は `macos-universal2` 以外の tag では slice 検査に入らない。
つまり **`verify_native_binary.py linux-x86 <macho>` も
`verify_native_binary.py windows-arm64 <elf>` も ok を返していた**（実測）。
CI の tag 打ち間違いが「その検査を無効化する」方向に倒れる fail-open。

- 修正: base tag → 期待コンテナ形式の閉じた表（`_FORMAT_BY_BASE_TAG`）を導入し、
  未知 tag・format 不一致は hard fail（`windows-*` は元から fail-closed だったので
  3 形式すべてが同じ向きに揃った）。
- 検証: 既存 40 テストは無変更で緑、追加した cross-format / typo tag ケースも緑。

### 修正 4: zizmor の行スコープ ignore が 4 件ズレて HIGH 4 件が復活

`2a173c4` は abi3-import ジョブから 10 行を削除したため、`.github/zizmor.yml` の
行番号 ignore のうち後半 4 件（integration の setup-uv、fuzz-smoke の rust-cache、
pgo-measure の rust-cache / setup-uv）が **10 行下を指したまま**になっていた。
CI pin の zizmor **1.31.1** で実測: `zizmor --offline .github` =
`63 findings (11 ignored, 48 suppressed, 4 high)`。Advanced-Security モードのため
run は緑のまま、Security タブに HIGH 4 件が積まれる状態だった。

- 修正: 13 件の行番号を現行 native.yml に一致させ（149/298/312/509/522/625/638/
  728/742/1098/1256/1350/1362）、再発防止に
  `tests/test_distribution.py::test_zizmor_line_scoped_ignores_point_at_the_live_cache_steps`
  を追加（ignore 一覧と `rust-cache@|setup-uv@` の実在行を機械比較）。
- 検証: 修正後 `zizmor --offline .github` = **No findings to report (15 ignored, 48
  suppressed)**。変異テスト（1 行だけ戻す）で新テストが FAILED することを確認。

### 修正 5: size-budget の形状契約が「数だけ」だった

`found -lt 10` は 11 本以上を許し、**10 本あれば中身が違っても通る**（例:
`windows-arm64t` 欠落 + 余計な 1 本 = 10）。`<tag>` → 期待ファイル名
（`.pyd` / `.abi3.so` / `.abi3t.so`）の完全一致検査に変更し、`-ne 10` に締めた。
合成 artifact ツリーで 3 ケース（正常 / 誤命名 / ネストした LCA）を実測して確認。

### 修正 6: その他の小さな実バグ

- `scripts/build-native.sh`: `PYTHON="$(command -v python3 || command -v python)"`
  は両方失敗時に **代入自体が非 0 → `set -e` が先に落ち、用意した診断文が出ない**
  （実測: stderr 空のまま exit 1）。`|| true` を足して診断を生かした。
- `native/crates/znn-codec/src/znn_tensor.rs`: `assert!(dtype == "F4" || true);`
  = 恒真の死んだ断言（サブバイト 3 dtype はすべて 7 elems がバイト境界に乗らない）。
  削除し、意図をコメントで残した。
- `.github/workflows/native.yml`: `abi3-import-windows-arm64` は「ARM64 実機で
  import する」ことが存在理由なのに **interpreter の arch 断言が無かった**
  （`0905099` の断言は誤って linux 側ジョブに入り `2a173c4` で削除されていた）。
  同ジョブへ `platform.machine()` 断言を戻した。あわせて integration の ARM64
  2 セルに `architecture: arm64` を明示（他セルは空 → 従来どおり runner 既定）。
- docs: README ×4 の「全 artifact ≤5 MB」は macOS universal2 fat（実測 6.4 MiB）と
  矛盾していたため「per architecture slice ≤5 MB / fat ファイルは 10 MB」へ精密化。
  MEMO §1.1 の恒久規程「8 本合計」→「10 本合計」（実出荷構成に同期）。Plan §3.4.2 の
  「許容 Python import は常に `python3.dll`」も flavour 依存へ修正（修正 2 の記録）。

### 追加したテスト（甘かった箇所の穴埋め）

- `tests/test_build_native_script.py`: ARM64 ツールチェインガードを**文章検査から
  挙動検査へ**（fake `uname`/`rustc`/`maturin` を PATH 先頭に置き、x64 host では
  拒否・arm64 host では build へ進むことを両方向で固定）。`--pgo-train` の
  「受理される側」、case 表の arch+flavour（`<tag>t` に `ft` が無いと abi3
  バイナリを `t` ディレクトリへ入れてしまう）も固定。死んだ `_run` 呼び出しを削除。
- `tests/test_native_loader.py`: `scripts/bench/front/cross_check.py` の
  platform→tag 写像を loader と機械比較（`f63900e` で実際にズレた箇所）。
- `tests/test_verify_native_binary.py`: closed tag 表・flavour 依存 forwarder・
  **コミット済み実 artifact 全 8 本**を自身の tag で検証（ARM64 2 本は未公開のため
  main 公開後に自動参加）。
- 変異テストで捕捉力を実証: dispatch の `ft` 落とし = 2 件 FAIL、
  `--pgo-train` 受理リスト削除 = 1 件 FAIL、rustc host ガード反転 = 4 件 FAIL、
  cross_check の windows-arm64 削除 = 1 件 FAIL、zizmor 行番号 1 件戻し = 1 件 FAIL。

### ゲート実測（本セッション、すべて緑）

- `cargo fmt --all -- --check` / `cargo clippy --workspace --all-targets
--all-features -- -D warnings` / `cargo test --workspace --exclude mm-core`
- `pytest tests` = **365 passed, 5 skipped**（開始時 322 passed / 1 skipped）
- `ruff check` / `ruff format --check` / `mypy`
- `prettier --check`（README ×4・Plan・MEMO・native README・native.yml・zizmor.yml）
- `zizmor --offline .github`（1.31.1 = CI pin）= 0 findings
- `actionlint` = 既知の runner label 情報不足のみ（`windows-11-vs2026-arm` は
  GitHub 公式ドキュメントに記載済みの実在ラベル）

### 次アクション（ユーザ確認待ち）

- 本セッションの修正は dev へ push 済み。**native / CI / Security の実走結果は
  次ターンでユーザが要求した時点で確認**する（第 1.1 節「CI 実行結果の確認」規程）。
- `native-bin` の 10 本化（`windows-arm64` / `windows-arm64t` の実バイナリ）は
  main push の `publish-native-bin` が行う。dev のままだと
  `tests/test_verify_native_binary.py` の実 artifact 4 セルと
  `test_native_loader.py` の ARM64 実体セルは skip のまま（意図どおり）。

## 23. セッション 2026-12-02（第 2）— ローダーの Windows アーキテクチャ判定という機能バグと、検証の残穴

> §22 と同じ dev を独立に精査した並行セッション。§22 が CI 赤・検証器の空振り・
> zizmor 行ズレを担当し、本節はその**取りこぼしの補完**である。統合時は §22 の修正を
> すべて受け入れたうえで、重複する修正（znn-codec の lint、検証器の closed tag 表、
> ARM64 断言、size-budget 形状契約）は §22 側の実装を採用し、本節の差分だけを積んだ。

### 23.1 本命: Windows のタグは「CPU」ではなく「解釈系」で決めなければならない

Phase 7 の `windows-arm64` 対応は `platform.machine()` で振り分けていた。ところが
CPython の `platform._get_machine_win32()` は **WMI に CPU のネイティブ
アーキテクチャを問い合わせてから**環境変数へフォールバックする（一次ソースで確認:
`Lib/platform.py` の v3.12.0 / 3.12.11 / 3.13.0 / 3.13.5 / 3.14.0 / 3.15.0 すべてに
`_wmi_query('CPU', 'Architecture')` 経路があり、コメントは
"WOW64 processes mask the native architecture"）。

帰結: **ARM64 Windows 上で x64 エミュレーション動作する解釈系は `ARM64` を報告**する。
Phase 7 の写像はこれを `native-bin/windows-arm64/` へ送るが、x64 プロセスは ARM64 の
`.pyd` をロードできない（`DLL load failed: not a valid Win32 application`）。
すぐ隣にある x64 成果物は正常に動くのに、ネイティブコア全体がデグレードする。
Windows on ARM で CUDA 版 PyTorch を使う構成（Arm ネイティブ wheel は CPU 専用）が
まさにこの構成であり、特殊ケースではない。

CI では検出できない: ARM64 セルはすべて `architecture: arm64` の解釈系を入れており、
ローダーのテストも `platform.machine()` を偽装していた（＝シグナル自体を検証して
いなかった）。**Phase 7 の 12 の成功条件のどれもこの構成を覆っていない。**

- 修正: `_windows_process_arch()` を新設し、**プロセス側**の信号で判定する。
  `PROCESSOR_ARCHITECTURE`（AMD64 / ARM64 / x86 — Windows が全プロセスに設定）を第一、
  無ければ `sysconfig.get_platform()`（`win-amd64` / `win-arm64` / `win32` —
  解釈系自身のビルド文字列由来）へフォールバック。x86（32bit）・ia64・ARM64EC は
  成果物が無いので fail-closed。Linux/macOS は従来どおり `platform.machine()`
  （Rosetta/マルチアーキではプロセスを表す）。
- 未対応理由も解釈系アーキテクチャを含めるようにした（x64 解釈系 + ARM64 ハードは
  **対応構成**なので「no prebuilt native core for Windows/ARM64」だけでは誤診になる）。
- `scripts/bench/front/cross_check.py` は依存なしで動かす必要があるため
  `sysconfig.get_platform()` で同じ規約を写像（`tests/test_native_loader.py` の
  §22 の機械比較テストも、Windows 行にプロセス arch の信号を渡す形へ拡張して
  空比較にならないようにした）。
- テスト: エミュレーション行列（CPU 名が ARM64 でも process=AMD64 →
  `windows-x86_64[t]`、逆方向も固定）、`sysconfig` フォールバック、32bit/ARM64EC の
  fail-closed、理由文、そして `load()` が **windows-x86_64 から import した**ことを
  MARKER で固定（回帰の本体）。変異テスト（process arch を見ずに machine へ戻す）で
  6 件 FAIL を確認。

### 23.2 publish 台本（10 本の唯一の書き手）にテストが無かった

`publish-native-bin` の staging は main push でしか走らず、間違えれば全利用者に
届く（Windows の GIL/abi3t は同名 `mm_core.pyd` なので誤分類は ABI 不一致の配布）。
`tests/test_publish_staging.py` を新設し、**native.yml の当該 step の heredoc を
実行時に抽出して**合成 artifacts ツリーに対して実行する:
`<tag>/` 正規レイアウト（バイト一致）・flavour 欠落・重複 tag・裸 `.pyd` の拒否・
LCA 剥離の content 分類・検証 step の 10 パス。step 名が変われば明示的に落ちる。
変異（タグ誤記 / タグ削除）で 1〜3 件 FAIL を確認。

### 23.3 `.gitignore` の事実誤り（Windows 成果物の誤コミット防止が説明されていなかった）

「`.pyd` 用のルールは無い」と書かれていたが、実際は先頭の `*.py[cod]` が `.pyd` を
被覆しており、これが Windows ワークツリーからの debug ビルド誤コミットを防いでいる
唯一の仕組み。コメントを実態へ直し、`tests/test_distribution.py` に
`git check-ignore` による 8 種のファイル名の被覆テストを追加（`*.py[cod]` を消す変異で
ARM64 の 2 本だけが FAIL することを確認）。

### 23.4 検証器を linux / macOS の CI に接続（`lipo -info` は何も断言しない）

`lipo -info` は slice を**表示するだけ**で、thin なファイルでも exit 0。つまり
universal2 の主張には CI 上の断言が一つも無かった。macOS の 2 成果物を
`verify_native_binary.py` に通し（両 slice の実在 + FAT_MAGIC_64 の 32byte エントリ）、
linux の 4 成果物も同スクリプトで検証する（`readelf -V` が見ない e_machine と
「versioned libpython を DT_NEEDED に持たない」= abi3 の約束）。
`check_macho` は 4byte 未満のファイルで `struct.error` を投げていたので、
JSON レポート + exit 1 に直した（macOS tag × 空ファイルで実測）。

### 23.5 ゲート（本セッション実行分・すべて緑）

`pytest tests -q` = **376 passed / 6 skipped**（skip = torch 無し 1 /
dev 追跡成果物が `scan_diagnostics` 以前 1 / 未公開の Windows ARM64 成果物 4）、`ruff check` / `ruff format --check` /
`mypy` / `prettier --check .` / `actionlint`（runner-label の既知 FP を除く）/
`zizmor --offline .github`（1.31.1, No findings）/ `cargo fmt --check` /
`cargo clippy --workspace --all-targets --all-features -- -D warnings` /
`cargo test --workspace --exclude mm-core`。CI の実走確認はユーザー指示時（次ターン）。

## 24. セッション 2026-12-02（第 3）— ARM64 断言の格上げと利用者向け文書同期

> §22 / §23 と同じ dev を並行に精査した 3 本目のセッション。§22 の検証器・
> size-budget・znn-codec・zizmor と、§23 のローダー（`_windows_process_arch`）・
> publish 台本テスト・`.gitignore`・検証器の CI 接続は**すべて受け入れた前提**で、
> 残っていた差分だけを記録します。

### 24.1 ARM64 の arch 断言が、検出したい事象を見逃していた

§22 が `abi3-import-windows-arm64` へ戻した断言（および build job 側の同型）は
`platform.machine()` を見ていました。ところが Windows の `platform.machine()` は
WMI 経由の**物理 CPU**（§23.1 が同じ一次ソースで確認済み）なので、
**ARM64 実機で x64 解釈系が動いている**という、まさに検出したかった構成で
`ARM64` を返して PASS します。言い換えると断言が「恒真に近い」状態でした。

- 修正: 3 か所（`native-build-windows-arm64` の Import smoke /
  `abi3-import-windows-arm64` の断言ステップ / `integration` の ARM64 セル）を
  同一の正準ブロックへ統一。判定は §23 のローダーと同じ信号
  （`PROCESSOR_ARCHITECTURE` が `arm64`/`aarch64`（未設定は許容 = 次の信号が決める）、
  `sysconfig.get_platform() == "win-arm64"`）+ ハードウェア `platform.machine()`。
  `integration` の ARM64 セルは x64 解釈系でフル pytest を走らせると無関係な
  失敗の連鎖になり真因が読めないため、新規に追加しました。
- 実測: 4 通り（正常 / env=AMD64 / hardware=AMD64 / env 未設定）でロジックを検証。
  **x64 解釈系 + ARM64 ハードウェア = exit 1**（旧断言は PASS）、正常系 = exit 0。
- テスト: `tests/test_distribution.py::test_windows_arm64_jobs_assert_the_interpreter_platform`
  で 3 ジョブの断言内容を機械固定（ubuntu 専用 `abi3-import` に ARM64 断言が
  入っていないことも検査 = 2a173c4 の赤化の再発防止）。変異（旧 native.yml）で FAILED。
- zizmor: 追加ステップで行が動くため 13 件を実ファイルから再導出し、
  `zizmor --offline .github`（1.31.1）= 0 findings。§22 の機械比較テストが守ります。

### 24.2 利用者向け文書に「Windows は解釈系のアーキテクチャで選ぶ」を追加

§23 は開発者向け（`native/native-bin/README.md`）に書きましたが、
**利用者が自分の環境でどちらの成果物が使われるかを説明できる記述が
user-facing 文書に無かった**ため、4 言語すべてへ 1 段落ずつ追加しました。

- `README.{md,ja.md,zh-CN.md,zh-TW.md}` / `docs/USAGE{,.ja,.zh-CN,.zh-TW}.md`:
  成果物表の直後に「Windows では**解釈系の**アーキテクチャで選ばれ、CPU では
  選ばれない（ARM64 機上の x64 CPython は x64 エミュレーションで動くため
  x86_64 バイナリを使う）」。
- `native/README.md`: ローダー判定の開発者向け説明（§23 の実装名
  `_windows_process_arch()` と cross_check の写像一致テストまで含む）。
- `Agent/Plan.md` §3.7: 作業 1 の完了条件 15 項目を根拠付きで実態へ同期。
  ユーザー専任の 2 項目（main publish / fresh clone）は未チェックのまま
  理由と再開条件を明記（「対応済み」とは書かない）。

### 24.3 ゲート実測（本セッション、すべて緑）

- `pytest tests -q` = **377 passed / 6 skipped**（§23 の 376 に本節の
  distribution テスト 1 件を加えた数）。
- `ruff check` / `ruff format --check` / `mypy` / `prettier --check .`
  （README ×4・USAGE ×4・native 2 文書・Plan・MEMO・native.yml・zizmor.yml）/
  `zizmor --offline .github`（1.31.1）/ `actionlint`（runner-label の既知 FP のみ）/
  新規 shell ブロックの `bash -n` 全件。
- 出荷済み Windows 4 成果物（main から取得）: PE machine `0xaa64` / `0x8664`、
  flavour フォワーダ `python3.dll` / `python3t.dll` を検証器で実測（すべて ok）。

### 24.4 依存の CRITICAL advisory を解消（cross-spawn）

push 後の Security run が osv-full で失敗していたので原因を特定しました。
リポジトリ側の変更ではなく、**advisory フィードの更新**（published
2026-12-01T02:58:48Z）が原因です。

- 検出（job log 実測）: scanner `Exit code: 1` → `results.json` 未生成 →
  reporter が「OSV-Scanner failed without writing results.json」で fail。
  reporter サマリは「1 Critical / 1 vulnerability can be fixed」。
- advisory: `GHSA-ghv9-86vm-4v8m` = CVE-2026-137199
  「cross-spawn: Command injection on Windows when spawning batch files」
  （CVSS 9.2・npm・7.0.0–7.0.6 が対象・7.1.0 で修正。6.x は 6.0.7）。
  ローカルの osv-scanner v2.7.1 でも同じ `pnpm-lock.yaml` 2 件を再現。
- 対応: `pnpm-workspace.yaml` の overrides に `cross-spawn: "7.1.2"`
  （依存元は **eslint 10.15.0 = dev のみ**。出荷 `web/` には入りませんが、
  Security ゲートが赤なので解消）。7.1.2 は 2026-11-29 公開で pnpm 12 の
  minimumReleaseAge を満たすため exclude 不要。
- 検証: `pnpm install --frozen-lockfile` 緑 / osv-scanner 再走査
  = **No issues found** / `pnpm typecheck`・`lint`・`format:check`・
  `pytest 377 passed 6 skipped` 緑 / `pnpm build` はバンドル byte 同一
  （`web/version.yaml` の build_time のみ動くので dev 依存のみの前例 5fd2b22 に
  倣い web/ は未変更）。
- 補足: `pnpm lint:css` は本サンドボックスの Node 20 で `Set.prototype.union` が
  無いため stylelint 18 が起動できません（CI は Node 26.10.0 固定・変更前後で
  同一の失敗を確認 = 環境要因）。

### 24.5 残件

- **dev の CI 実走確認は未実施**（§1.1 の規程どおりユーザ指示時）。確認対象 =
  native-test ×4 の復緑（§22）・ローダーの解釈系判定（§23）・本節の 3 断言
  ステップ・size-budget の形状契約・zizmor 0 findings。
- fresh clone での ARM64 import は実機（ARM64 Windows）が無いため未検証。
  CI の `abi3-import-windows-arm64` を代替根拠とします。

## 25. セッション 2026-12-02（第 4）— 検証器（verify_native_binary.py）のトランケーション耐性という契約違反

> §22 / §23 / §24 と同じ dev を独立に精査した 4 本目のセッション。
> §22〜§24 の修正（closed tag 表・flavour 依存フォワーダ・ローダーの解釈系
> アーキテクチャ判定・publish 台本テスト・zizmor 行ピン）は**すべて受け入れた
> 前提**で、残っていた差分だけを記録します。dev tip = `e01fa77`
> （本セッション開始時）。

### 25.1 本命: 「JSON レポートはどちらの場合も出力する」が 3 形式のうち 1 か所しか守られていなかった

`scripts/verify_native_binary.py` の docstring 契約は「Exit code 0 = all checks
passed; **the JSON report is printed either way**」です。§23.4 は
`check_macho` の magic 読み取り（4 バイト未満）についてのみこれを守るように
修正しましたが、**同じクラッシュ族が残り 2 パスと深部に 5 か所**残って
いました（すべて実測・再現手順も本節の pytest に固化）:

| #   | 経路          | 入力                                                                                                                        | 旧挙動                                                                          |
| --- | ------------- | --------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| 1   | `check_pe`    | 64 バイト未満の MZ ファイル（0 バイト成果物・途切れたコピーを含む）                                                         | `e_lfanew` 読み取り（0x3C）で `struct.error`                                    |
| 2   | `check_pe`    | PE シグネチャでちょうど終わるファイル（`data[pe_off:pe_off+4] == b"PE\0\0"` が成立し得る）                                  | machine 読み取り（pe_off+4）で `struct.error`                                   |
| 3   | `check_elf`   | 6〜63 バイトの ELF（magic + class/data は正しい）                                                                           | `e_machine`(18) / `e_shoff`(0x28) / `e_shnum`(0x3C) のいずれかで `struct.error` |
| 4   | `check_elf`   | **大きな .so の部分コピー**（3.5 MB 級が 100 KB で途切れた場合。64 バイトヘッダは完全に正当だが `e_shoff` が EOF 外を指す） | セクションループで `struct.error`                                               |
| 5   | `check_macho` | fat ヘッダがスライス数を主張するが arch テーブルが EOF 外（§23.4 の修正は 8 バイトの magic 読み取りのみを守っていた）       | `struct.unpack_from(">i", data, 8+i*stride)` で `struct.error`                  |

さらに精査中に **6 番目**を発見: `check_elf` の冒頭判定
`data[4] != 2 or data[5] != 1` は**直接インデックス**なので、4/5 バイトの
`\x7fELF` スタブはガードの前段で `IndexError` で死にます（スライス比較なら
`b""` を返して失敗する）。

- **方向の評価**: いずれも exit code は非 0 のまま（未捕捉例外 = exit 1）なので
  **CI ゲートの検出方向は弱まっていません**。侵害されていたのは報告契約の
  方向 — CI ログに機械可読な理由 JSON ではなく素のトレースバックが出る。
  ただしこの契約は §23.4 が修正した根拠そのもの（「A truncated file … must
  reach the JSON report, not escape as struct.error」）であり、同じ文章が
  docstring に書かれたまま残っていた。
- **修正**: 3 形式すべてに (a) ヘッダ長ガード（ELF64 = 64 B / PE DOS
  ヘッダ = 0x40 / Mach-O magic = 8 B）・(b) 構造体が指す先の範囲ガード
  （PE の machine フィールド / Mach-O の fat arch テーブル / ELF の
  セクションヘッダテーブル終端）・(c) **構造ウォーク全体のセーフティネット**
  （ファイル自身のオフセット駆動で動く sh_offset / vn_next / 文字列テーブル
  が EOF 外を指す場合を `struct.error`/`ValueError`/`IndexError` →
  `malformed or truncated ELF64 container: {exc!r}` の JSON 失敗へ変換）。
  (c) は列挙し尽くせない破損も契約へ収める網で、検出方向は変わらず
  （例外脱出も既に exit 1）・例外の repr を理由に残すため診断性も落ちない。
- **実害の評価（正直に）**: 到達経路は「ビルド成果物のアップロード/ダウンロード
  が途中で切れた」等の異常時のみで、正常系では発火しません。したがってこれは
  **検証ツールの品質バグ**（契約違反 + ログの機械可読性喪失）であって
  配布経路の機能バグではありません。修正は最小差分（ガードの追加のみ、
  正常系の判定ロジックは無変更）とし、コミット済み実成果物 8 本
  （linux ×4 / macos ×2 / windows-x86_64 ×2）が修正後も全て ok であることを
  実測で確認しました。

### 25.2 PE インポート名スキャンの case-blindness（fail-open 方向）

§22 の修正 2 は「regex が abi3t の `t` 名を拾えず空振り」を直しましたが、
スキャン `python3[a-z0-9_]*\.dll` は**大文字小文字を区別する**まま残って
いました。Windows の PE インポート名解決は case-insensitive なので
`Python312.dll` はバージョン付き参照そのもので拒否したいのに、現行スキャンは
これを**一切拾えません**（= 規則が発火できない fail-open。§22 と同じ失敗族）。

- 修正: `re.IGNORECASE` + `.lower()` 正規化。`PYTHON3.DLL` はフロワーダー
  として合格（ローダーにとって同一の DLL）、`Python312.dll` はバージョン付き
  参照として不合格。
- 実害評価: 現行 pyo3/maturin は小文字の名前を emit するため**現実の成果物では
  発火しない**（コミット済み windows 2 本で case-insensitive スキャンが同一の
  1 件のみを検出することを実測）。ただし規則の意図（バージョン付き参照は
  すべて検出）と実装が乖離している状態は放置しない方針（§22 と同じ判断）。

### 25.3 CLI usage-error 経路の一貫性

`--glibc-floor` を**値なしで**渡すと `argv[i]` の範囲外アクセスで
`IndexError` トレースバック（exit 1）。他の usage エラー（引数過多/過少）は
usage バナー + exit 2 です。値取りフラグの取り忘れも同じ usage エラーとして
扱うように 1 ガード追加。

### 25.4 追加したテスト（+30、変異テスト 9 件で捕捉力を実証）

`tests/test_verify_native_binary.py`:

- `TestMachoSlices::test_fat_table_beyond_the_file_reports`（fat 2 種 ×
  nfat 2/3 = 3 ケース）
- `TestTruncatedContainers`（新クラス）: 短い PE（5 サイズ × 2 タグ）・
  シグネチャで終わる PE・短い ELF（5 サイズ × 2 タグ）・magic スタブ 3 種
  （IndexError 穴の固定）・**セクションヘッダが EOF 外の大きな ELF**
  （部分コピーシナリオ）・セクション内容が EOF 外の破損 ELF
  （セーフティネットの固定）・3 形式の正当コンテナが影響を受けないことの固定
- `test_the_dll_scan_is_case_insensitive`（6 ケース: 大文字フロワーダー
  合格 ×3 / 大文字バージョン付き不合格 ×2 / flavour 誤り ×1）
- `TestCli::test_a_dangling_glibc_floor_flag_returns_usage`
- 変異テスト（該当ガードを 1 つずつ戻す）: **9 変異すべて CAUGHT**
  （PE 長ガード / PE machine ガード / ELF 長ガード / class-data のインデックス
  復帰 / ELF セクションテーブルガード / Mach-O fat ガード / ELF セーフティ
  ネット / case-insensitive 復帰 / dangling-flag ガード）。復元後 102 passed。
- セッション開始時 376 passed / 7 skipped → 終了時 **406 passed / 6 skipped**
  （skipped = torch 1 / dev 未追跡成果物 1 / 未公開 ARM64 成果物 4 —
  §24.5 と同一、残り 1 件の skip は本環境へ huggingface_hub を導入したことで
  pass 化）。

### 25.5 精査して「修正しない」と判断した箇所（誤修正防止の記録）

- **`native.yml` 冒頭コメント（6-7 行目）「the ARM64 Windows runner
  additionally gates the ARM64 host triple」**: `native-test` ジョブには
  host triple を断言するステップは存在しません（`0c20f8e` がコメントだけ
  追加してステップは作らなかった）。ただし同ジョブは windows-11-vs2026-arm 上で
  ワークスペース全体の fmt/clippy/test を aarch64-pc-windows-msvc のホスト
  ツールチェインで実行するため、triple が壊れればジョブは赤になります
  （= 実効的な検証はある）。また ARM64 host triple の**明示ゲート**は
  `native-build-windows-arm64` 側（`build-native.sh` の rustc host 検査 +
  解釈系アーキテクチャ断言）に存在します。コメント文言の精密化は
  ワークフローの行ズレ → zizmor 行番号 13 件の再ポイント →
  機械比較テストの更新という連鎖を誘発するため、実害ゼロの今回は見送り
  （本記録が根拠）。今後 native.yml を編集する機会に併せて直すのが妥当。
- **検証器に壊れたパスを渡した場合のトレースバック**（FileNotFoundError /
  IsADirectoryError）: 契約の「either way」は検証結果の成否についての文言で
  あり、オペレーターの打ち間違い（usage error）ではトレースバックの方が
  むしろ診断しやすい。`--glibc-floor` の値欠落だけが「usage エラーなのに
  クラッシュ」だったので 25.3 のみ修正。
- **`scripts/bench/front/cross_check.py` が flavour（`<tag>t`）を考慮しない件**:
  GIL 専用の写像です（`_base_platform_tag` と同じ表）。フリースレッド解釈系で
  実行されると `.abi3.so` が解決できず import に失敗しますが、その場合は
  `{"skipped": ...}` を返してハーネスが skip 扱いにする設計（docstring 明記）
  であり、CI では `matrix.tag == 'linux-x86_64'`（GIL セル）でのみ起動する
  ため**設計どおり**。`tests/test_native_loader.py` が loader の base tag との
  機械比較で drift を監視済み。
- **`py/native.py`**: §23 の `_windows_process_arch()` 実装を独自に再精査
  （`PROCESSOR_ARCHITECTURE` の既知値網羅: AMD64/EM64T/x86_64 → x86_64、
  ARM64/AArch64 → arm64、x86/ARM64EC/IA64 → fail-closed、空白値 →
  sysconfig フォールバック、`PROCESSOR_ARCHITEW6432` は 32bit プロセス
  （= もともと fail-closed）でのみ意味を持つため不要）。
  **新たなバグは見つからず**。`is_free_threaded` の 2 信号
  （`Py_GIL_DISABLED` / `abiflags` の `t`）も検証済み（`abiflags` の字母は
  d/m/u/t のみで `t` はフリースレッド専用）。
- **`scripts/build-native.sh`**: ARM64 target 表（10 本）・`--pgo`/`--pgo-train`
  の受理規則・`win_arm64` wheel glob（`cp315*abi3t*win_arm64.whl`）・
  rustc host ガードを再精査。**新たなバグなし**（§22/§23/§24 修正後の状態）。
  **2026-12-02（第 6 セッション）での訂正**: この記述は誤りでした —
  `rust_host="$(rustc -vV 2>/dev/null | sed …)"` が rustc 不在のとき
  `set -e` + pipefail で**無言死**（exit 127・stderr 空・診断文不出力）する
  実バグが残っており、§27 修正 3 が `|| true` + 明示診断で修正しました
  （§22 修正 6 が `PYTHON=` に直したのと同一の罠。本セッションは
  「ホストガードの*条件*」を検証して「ガードが到達不能になる経路」を見落と
  していた）。§25.5 の他の「修正しない」判断は §26.4 / §27.4 が独立再検証
  して踏襲。

### 25.6 ゲート実測（本セッション、すべて緑）

- `pytest tests -q` = **406 passed / 6 skipped**
- `ruff check` / `ruff format --check`（**CI ピン ruff 0.17.5** で実行。
  サンドボックス初期状態の ruff 0.11.2 は UP038 を既存コード 5 件に誤報告
  するため、ピン版で再判定）
- `mypy` = Success: no issues found in 16 source files
- `zizmor --offline .github`（**CI ピン 1.31.1**）= No findings (15 ignored,
  48 suppressed)
- `prettier --check`（Agent/MEMO.md・Agent/Plan.md・README.md — Python は
  .prettierignore 対象外 = ruff 管轄）
- コミット済み実成果物 8 本を修正後の検証器で再検証（macos 2 本は fat 両
  スライス・linux は glibc 床と DT_NEEDED・windows はフォワーダ）= すべて ok
- GitHub Actions の追加設定は不要: 本修正は `ci.yml`（pytest）と `native.yml`
  （ビルド 6 セルの検証器実行）の既存トリガー（push: [main, dev]）で自動検証
  される。実走結果の確認は §1.1 の規程どおりユーザー指示時（次ターン）。

### 25.7 残件

- dev の CI 実走確認（本セッション分を含む §22〜§25 の累積）はユーザ指示時。
  確認対象に本節の追加: `native-build-*` 6 セルの検証器ステップが
  新ガード下でも緑であること（= 実ビルド成果物がヘッダ長・範囲ガードに
  合格すること）。
- §25.5 に記録した native.yml 冒頭コメントの文言は、次回のワークフロー編集時に
  併せて精密化する（zizmor 行番号の再ポイントを同時に実施すること）。

## 26. セッション 2026-12-02（第 5）— §25 との統合と、size-budget 台本の pytest 化・検証器ネットの幅固定

> §25 と**同じ dev tip（`e01fa77`）を独立に精査した並行セッション**の統合
> 記録。§23 の前例（「§22 の修正をすべて受け入れ、重複は §22 側の実装を
> 採用し、本節の差分だけを積む」）と同じ手順で処理した。

### 26.1 統合: §25 の検証器実装を全面的に採用（自コミットは破棄）

本セッションも §25 と同一の「JSON レポートは either way」契約違反を独立に
再現していた（PE 2 経路 / ELF 3 経路 / fat arch テーブル / `--glibc-floor`
値欠落 = 8 経路・変異 8 件で自テストの捕捉力まで実証済み）。push 時点で
remote dev に `b330fe4`（§25）が存在したため、**§25 側の実装を採用し、
自側の重複修正（`TestTruncatedOrCorruptContainers` 13 テスト + Plan §3.4.2
追記）は破棄**した。採用の根拠:

- §25 は本セッションの 8 経路をすべて含み、さらに 2 件を先に見つけていた:
  **`data[4]` / `data[5]` の直接インデックス**（4/5 バイトの `\x7fELF`
  スタブで IndexError。スライス比較へ修正）と **PE インポート名スキャンの
  case-sensitivity**（fail-open 方向 — 本セッションは「出荷 4 本に case 変異
  なし・誤検知リスクと釣り合わない」と**修正を見送った判断**だったが、
  §25 は実成果物 2 本で case-insensitive が同一の 1 件のみ検出することを
  実測したうえで修正しており、リスク評価が完了しているため問題ない）。
- 統合後の独立検証（本セッション独自の再現 12 ケース + argv ケースを
  §25 実装に対して実行）= **すべて exit 1 / exit 2、クラッシュ 0 件**。
  実成果物 8 本もすべて exit 0 のまま。
- §25 の変異 9 件についても本セッションが独立に再実行 = 8 件 CAUGHT。

### 26.2 本命（§25 が見逃していた差分）: セーフティネットの「幅」が無テストだった

§25 実装に対する**独立変異テスト**で 1 件 SURVIVED があった:
`except (struct.error, ValueError, IndexError)` を `except struct.error` へ
狭めても §25 のテストは**全緑のまま**だった。つまり net の 3 アームのうち
`struct.error` しか固定されておらず、ValueError / IndexError アームは
列挙されているだけで誰も検証していない状態（= 「両端を個別にテストしても
接続部が無テスト」の接合部型ギャップ、§4.5 の反復パターン）。

- 修正: `TestTruncatedContainers` に 2 セル追加
  （`sh_link` がセクション表の範囲外 → `sections[sh_link]` の IndexError /
  DT_NEEDED の文字列オフセットが EOF 外 → strtab 走査の ValueError）。
  追加後に同じ変異（net を struct.error へ狭める）= **CAUGHT**、
  復元で 104 passed。テストは 102 → 104。

### 26.3 size-budget 台本（ハードゲート）の pytest 化 — §25 も未カバーの差分

`size-budget` の「Enforce the size budget」ステップは配布のハードゲート
（1 本 5 MiB・10 本形状契約・40 MB advisory）だが、**§25 を含め誰も自動テスト
していなかった**（§22 修正 5 は合成ツリー 3 ケースの手動実測のみで恒久
テスト化されていない）。publish staging は §23.2 で pytest 化済みなのに
対になるサイズゲートだけが残っていた — publish は「誤配布が全利用者に届く」、
size-budget は「fail-open だと形状契約が無害化する」で、リスクの向きは
違うが両方ジョイント型ギャップ。

- `tests/test_size_budget.py`（新規 7 テスト）: ステップを **YAML パースで
  名前から抽出**（`run: |` ブロックのためテキスト固定不能。リネーム時は
  明示的に落ちる）し、`bash -e -o pipefail`（GitHub の既定シェルと同じ）+
  `GITHUB_STEP_SUMMARY` 一時ファイルで合成 `artifacts/` ツリーに対して実行:
  正常 10 本（summary 行の内容まで固定）/ 誤記名 tag / 11 本目の混入 /
  5 MiB 超過 / **FAT_MAGIC の content 検出で倍額化されること（対照: ELF
  magic では同サイズが不合格）** / LCA 剥離フラット配置 / 非バイナリ混在。
- 台本は GNU flavoured（`stat -c` / `od -An -tx1`）のため、実行可否は
  **ツールの実プローブ**で判定（macOS の BSD stat は skip。GitHub の Windows
  runner は Git の GNU coreutils が PATH にあるため実行される。§2.3 の
  「環境の癖」の趣旨 — プラットフォーム名ではなく道具そのものを問う）。
- **変異 5 件すべて CAUGHT**: 形状ループ削除 / `-ne 10`→`-lt 10` /
  FAT 判定削除 / 予算の無制限化（行削除は抽出アサートが先に発火）。
- `pyyaml` は ci.yml / native.yml 両方が pytest セルへ明示 install 済みで
  `py/manager.py` の module-level import でも既に必須のため依存は増えない。

### 26.4 精査して「不具合なし」と確認した項目（§25 と重複しない分）

- **ジョイント整合を機械比較**: base tag 5 種 ×2 flavour の 10 タグ集合が
  `py/native.py`（loader）/ `scripts/build-native.sh`（case 表）/
  `verify_native_binary.py`（closed tag 表）/ native.yml（publish staging・
  size-budget の 2 か所）/ `tests/test_publish_staging.py`・
  `tests/test_size_budget.py` の TARGETS / `test_verify_native_binary.py` の
  shipped artifacts の **7 か所で完全一致**、ファイル名契約
  （`mm_core.pyd` / `.abi3.so` / `.abi3t.so`）も全一致。§25.5 は loader・
  build-native.sh の個別再精査を記録しているが、7 ファイル横断の集合一致は
  本セッションが追加で機械確認した。
- **ARM64EC の向きを Microsoft 文書で照合**: Arm64EC の相互運用表
  （「x64/Arm64EC プロセスは x64 と Arm64EC バイナリをロードできる」・
  ARM64X は親プロセスの arch を継承）より、EC 解釈系が
  `PROCESSOR_ARCHITECTURE` に `AMD64` を報告する経路は x64 成果物へ到達し
  **ロード可能**（= 誤配送ではない）、`ARM64EC` 文字列が来た場合は §23 実装
  どおり fail-closed。§25.5 の既知値列挙（ARM64EC → fail-closed）に
  「AMD64 を報告する EC 経路は正当」という裏付けを補完する形。

### 26.5 ゲート（統合後・すべて緑）

- `pytest tests -q` = **414 passed / 7 skipped**（§25 統合後の 412/7 + 本
  セッション 2〔ネット幅〕。§25 の 406/6 との差は本環境が huggingface_hub
  を install していないため 1 件余分に skip する環境差 + size-budget 7 件 −
  破棄した自側重複 13 件の置き換え分）。**成果物なしモード**（ci.yml 相当 =
  `mm_core.abi3.so` を退避）でも 279 passed / 142 skipped で全緑
  （§1.2 の両モード規程どおり）。
- `ruff check` / `ruff format --check`（0.17.5 = CI ピン）/ `mypy` /
  `prettier --check .` / `actionlint`（既知 runner-label FP のみ）/
  `zizmor --offline .github`（1.31.1 = CI ピン）= No findings。
- 変異テスト: §25 実装の独立再現 9 件中 8 CAUGHT（残り 1 件 = ネット幅が
  §26.2 で固定済み）+ size-budget 5 件 = 統合後は**全変異 CAUGHT**。
- native.yml は 1 行も変更していないため zizmor の行スコープ ignore は
  無修正で緑（§22 の機械比較テストが守る）。

### 26.6 GitHub Actions のセッティング

**追加の設定は不要と判断した**（§25.6 と同一結論）。Phase 7 が必要とする
恒久ジョブは §21〜§24 で native.yml に揃っており、本セッションの修正は
テスト側のみ。dev push で native / CI / Security の 3 workflow が自動起動
する。実走確認は §1.1 の規程どおり**次ターンのユーザ指示時**（確認対象に
size-budget 台本テストが ubuntu / windows セルで skip なしで走ること・
macos セルで skip することを追加）。

### 26.7 残件

- dev の CI 実走確認（§22〜§26 の累積・ユーザ指示待ち）。
- fresh clone での ARM64 import は実機が無いため未検証（§24.5 と同一条件）。

## 27. セッション 2026-12-02（第 6）— dev tip の native workflow 赤の本体: Windows 専用テスト不具合 2 件（§25/§26 が見逃した差分）

> §25 / §26 と同じ dev tip（`e01fa77`）を独立に精査した並行セッションの
> 統合コミット。§23 の前例に従い、§25 の検証器実装（トランケーション耐性
> 3 層 + PE case-insensitive 化 + usage 経路）は**全面的に採用**し、自側の
> 重複修正（check_pe / check_elf のヘッダ長ガード・`--glibc-floor` 値欠落
> ガードとその 3 テスト）は破棄した — rebase 衝突として機械的に解決
> （verify_native_binary.py / test_verify_native_binary.py は §25 版を
> そのまま採用 = `git diff origin/dev` で差分ゼロ）。本セッションだけで
> 見つかった差分は次の 4 件。

### 27.1 起点: dev tip の native workflow は赤だった（§24.5 の「実走確認未実施」を回収）

GitHub Actions API 実測（`/actions/runs?branch=dev`、2026-12-02T21:46Z）:

| run           | head      | native 結論 | 失敗ジョブ                                                  |
| ------------- | --------- | ----------- | ----------------------------------------------------------- |
| `46977913418` | `e01fa77` | **failure** | integration ×3（windows-latest / windows-11-vs2026-arm ×2） |
| `46478278751` | `2a173c4` | failure     | native-test ×4（clippy = §22 修正 1 の既知件）              |
| `46445656066` | `695ab82` | success     | —（§22 が参照した緑 run）                                   |

`46977913418` の失敗は **integration ジョブの pytest ステップのみ**
（`Integration tests (pytest)`）。build / abi3-import / size-budget /
native-test は全て緑 = 配布経路そのものは健全。3 Windows セルとも
**同一の 2 テスト**が失敗:

1. `tests/test_build_native_script.py::test_non_windows_host_still_wins_over_the_toolchain_guard`
2. `tests/test_distribution.py::test_every_shipped_binary_name_is_gitignored`

いずれも `7fb580b` / `343ade2`（§22–§24 の修正群）で追加されたテストで、
**追加以降 1 度も Windows で緑になっていない**（直近の run は concurrency
の cancel-in-progress に中断されるか、clippy / 断言の別件で赤。Linux
サンドボックスの pytest は緑なので気づかれなかった — §24.5「dev の CI
実走確認は未実施」がまさにここに効いた）。§25 は verify_native_binary.py
のみを精査範囲とし、§26 は size-budget のみだったため、この赤は本
セッションが最初に回収した。

### 27.2 修正 1: fake `uname` は Windows の git-wrapper に必ず負ける → BASH_ENV の関数で上書き

`_fake_toolchain` は `uname` を PATH 先頭の fakebin に置いて「Linux ホスト」を
演出していた。ところが Windows runner の `shutil.which("bash")` は
`C:\Program Files\Git\bin\bash.EXE` = **git-wrapper**
（<https://gitforwindows.org/git-wrapper.html> —「Git/bin/bash.exe will set
MSYSTEM and PATH and spawn Git/usr/bin/bash.exe」）を返し、wrapper は
`<Git>\mingw64\bin`・`<Git>\usr\bin`・`%HOME%\bin` を **PATH の先頭へ追記**
する。よって本物の `/usr/bin/uname.exe` が fakebin より必ず先に解決され、
「Linux」のつもりのテストは MINGW64 の実 uname を見て OS ガードを通過し
maturin まで進んでいた（run `46977913418` のログで `FAKE maturin invoked` を
実測）。fake `rustc`/`maturin` が効いていたのは単に「/usr/bin に存在しない」
からで、PATH 先頭指定が効いていたわけではない — つまり ARM64 ガードの
テストは実ホストの影響を受け続けていた。

- 修正: `_fake_toolchain` は `uname` を **BASH_ENV のシェル関数**として定義して
  返す（PATH + BASH_ENV の辞書）。bash は非対話スクリプト実行前に BASH_ENV を
  source し、関数は PATH 探索より優先される — ホストに依らず効く
  （CI と同一の起動形 `bash --noprofile --norc -e -o pipefail` で実証）。
- 実証: 「本物の uname（/usr/bin）を PATH で fakebin より**前に**置く」構成で
  BASH_ENV 無し → OS ガード発火（実 uname が勝つ）、BASH_ENV 有り →
  fake の MINGW64 が勝ち maturin 到達。Windows の実条件（wrapper の先頭追記）
  を Linux 上で再現して両方向を固定した。
- 副次: fake スクリプトは `newline="\n"` で書くようにした（Windows の
  `Path.write_text` は既定で CRLF を書くため）。

### 27.3 修正 2: `git check-ignore --stdin` に CRLF が流れ込む（Windows 専用）

`test_every_shipped_binary_name_is_gitignored` は
`subprocess.run(..., input="\n".join(names), text=True)` でパスを git に渡して
いた。`text=True` の書き込みは改行を os.linesep へ翻訳するため、**Windows では
各行が `\r` 付き**で git に届く。git の check-ignore は `\r` をパスの一部として
扱い（実測: `\r\n` 区切りで渡すと 1 件も ignore 判定されない）、結果:

- 8 名中 7 名は `\r` 付きで「無視されていない」扱い → dev で追跡されている
  6 名は `git ls-files` で救われ、**`windows-arm64/mm_core.pyd` だけが未カバー**、
- `"\n".join` は最終行に改行を付けないため 8 番目（`windows-arm64t`）だけ
  `\r` なしで届き、ただ一人「ignored」として報告される — 失敗メッセージが
  `['native/native-bin/windows-arm64/mm_core.pyd']` と**1 件だけ**だった観測を
  完全に説明する。

修正: バイト入力 `("\n".join(names) + "\n").encode()`（末尾 LF も追記して最終行を
完全な行にする）+ `stdout.decode()`。Linux では挙動不変（LF が native）。

### 27.4 修正 3: `build_windows` の rustc 探索が set -e で無言死する（§25 の「build-native.sh 新たなバグなし」の反例）

`rust_host="$(rustc -vV 2>/dev/null | sed -n 's/^host: //p')"` は、rustc が
PATH に無いとき pipefail の 127 が**代入自体**の失敗となり `set -e` が先に落ちる
— 用意した診断文は一切出ず、**stderr 空・exit 127**（実測:
`env -i PATH=<fakebin without rustc> bash scripts/build-native.sh --target windows-arm64`
→ exit 127・stderr 0 行）。§22 修正 6 が `PYTHON=` に対して直したのと同一の罠
（あちらには「`|| true` が荷重を支える」コメントまであるのに、こちらは未対策
だった）。

- 修正: `|| true` 追加（荷重保持コメント付き）+ `rust_host` が空のときは
  「rustc not on PATH, or it printed no host triple」を明示（不正ホストの
  診断文と区別）。
- 回帰テスト `test_arm64_windows_without_rustc_reports_instead_of_dying_silently`
  を追加（rustc を置かない fake toolchain = `rustc_host=None`）。
  変異（`|| true` を外す）で 2 件 FAIL を確認。

### 27.5 その他: native.yml の「8 本」残存（Phase 7 の 8→10 移行の取りこぼし）

`native-bin-linux` upload step のコメントが「the publish job commits these
**eight** binaries」のままだった（publish は 10 本をコミットし、当該 job の
上げ物は 4 本）。「8→10」化の取りこぼしで、Plan §3.4.6 が「commit message は
『8 本』から『10 本』へ更新」と要求したのと同種。1 行のみの修正で行数を
変えない（zizmor の行スコープ ignore が行番号基準のため — §22 の機械比較
テストが実際に 1 行ズレを即座に検出した。§25.5 は「native.yml は 1 行も変更
していない」と書いたが、この取りこぼしは文言のみで実効検証には影響しない）。

### 27.6 ゲート実測（統合後、すべて緑）

- `pytest tests -q` = **416 passed / 7 skipped**（§26 統合後の 411 に本
  セッションのユニーク 2 テスト〔×2 パラメータ〕を加えた数。skip = torch
  無し 1 / huggingface_hub 無し 1（サンドボックス要因）/ dev 追跡成果物が
  `scan_diagnostics` 以前 1 / 未公開の Windows ARM64 成果物 4）
- `ruff check` / `ruff format --check`（ruff 0.17.5 = pyproject の pin と同一）
  / `mypy`（types-PyYAML 導入後 0 件）
- `bash -n scripts/build-native.sh` / `python -m py_compile scripts/verify_native_binary.py`
- `actionlint` 1.7.7 = 既知の `windows-11-vs2026-arm` ラベル FP のみ
- prettier（MEMO・Plan・native.yml を repo 相当オプションで）
- 変異テスト: rustc `|| true` 削除 = 2 件 FAIL を確認。§25 由来の検証器
  変異 9 件は §26.5 で独立再実行済み。修正 1・2 は Windows 専用のため本
  サンドボックスでは変異不能 — 代わりに（a）本物の uname を PATH 前面に置く
  構成で BASH_ENV の有無両方向、（b）`git check-ignore` への CRLF/LF 供給差、
  を直接実証した。

### 27.7 GitHub Actions のセッティング

**追加の設定は不要**（§25.6 / §26.6 と同一結論）。本セッションの修正は
テスト・台本・CI コメントのみで、ジョブ構成は不変。dev push で native /
CI / Security の 3 workflow が自動起動する。

### 27.8 残件

- dev の CI 実走確認（§22〜§27 の累積・ユーザ指示待ち）。本セッションの
  確認対象 = integration ×3 Windows セルの復緑（修正 1・2）と native-test ×4
  の維持緑。§27.1 の 2 テストは Windows 専用のため、このサンドボックスでは
  緑しか観測できない点に注意（CI が唯一の判定場所）。
- fresh clone での ARM64 import は引き続き実機が無いため未検証（§24.5 と同一
  条件 — CI の `abi3-import-windows-arm64` を代替根拠とする）。

## 28. セッション 2026-12-02（第 4・最終）— §26/§27 との統合と、uname 偽装の変異検出力

> §25 を push した直後に同一 dev tip を精査していた §26（`da08776`）と
> §27（`4a44238`）が相次いで統合コミットを push しました。本セッションは
> 自側の重複コミット（Windows 統合 2 テストの修正 = §27 修正 1・2 と同一の
> BASH_ENV / bytes 入力アプローチ）を**破棄**し、§23 の前例に従って
> push 済みの §26/§27 を全面的に採用したうえで、残る独自差分 2 件だけを
> 積み直したものです。

### 28.1 統合の内容（自コミット破棄の根拠）

§27 修正 1・2 は本セッションが独立に導いたのと同じ機構（`uname` を
`$BASH_ENV` のシェル関数へ・`check-ignore` への bytes 入力）で、かつ
rustc 不在アーム（`rustc_host=None`）の回帰テストを含む上位互換でした。
また §27 修正 3（`build-native.sh` の rustc 無言死）は §25.5 が見逃していた
実バグで、修正 4（native.yml の "eight binaries" コメント取りこぼし）も
本セッションの範囲外でした — いずれもそのまま採用。

採用版（`4a44238`）で全ゲートを再実行し緑を確認:
`pytest 417 passed / 6 skipped`（§26 統合後 411 + §27 の 6 = 2 テスト ×
3 パラメータの内 4 環境差分を含む数）・`ruff check`/`format`（CI ピン
0.17.5）・`mypy`・`prettier`・`zizmor 1.31.1`（CI ピン）No findings。

### 28.2 差分 1: §25.5 の誤結論を訂正（build-native.sh「新たなバグなし」）

§25.5 は「`scripts/build-native.sh` を再精査、新たなバグなし」と記録して
いましたが、§27 修正 3 がその反例（rustc 不在時の errexit 無言死）を発見
・修正済みです。恒久記録として誤りのまま残すのは不整合なので、§25.5 の
該当箇所に訂正注記を追記しました（誤検証の内容: 「ホストガードの*条件*」は
検証したが「ガード自体が到達不能になる経路」は見ていなかった）。

### 28.3 差分 2: uname 偽装の機構を Linux でも変異検出可能にした（§27.6 の「変異不能」は過大）

§27.6 は「修正 1 は Windows 専用のため本サンドボックスでは変異不能」と
記録し、BASH_ENV の有無両方向を手動実証で代替しました。しかし **PATH の
先頭に本物の uname を置けば同一条件が任意のホストで再現できる**ため、
変異検出は不可能ではありません:

- `test_the_uname_fake_survives_a_real_uname_ahead_of_it`（新規）:
  `shutil.which("uname")` の親ディレクトリを PATH 先頭に置いた
  （= Git Bash の git-wrapper が作るのと同じ順序）うえで、偽装した
  MINGW64 uname が台本に見えていることを固定（OS ガード素通り + maturin
  到達で判定）。
- 変異テスト（BASH_ENV を返さなくする = PATH のみの偽装へ戻す）:
  **本テストが Linux で FAILED**（本物の uname が "Linux" を返して OS
  ガードが発火し maturin に到達できなくなる）。復元で 42 passed。
  §27 版では Linux 実行は fakebin の `uname` ファイルが効いているため
  この退化を検出できず、Windows CI だけが判定場所でした。
- 補足: 判定に MINGW64 側（`_FAKE_UN_CHAIN["windows"]`）を使うのは
  「Linux 値」では本物の uname と区別できないため（Linux ホストでは
  本物も "Linux" を返す）。逆方向の判別こそが変異検出の要件。

### 28.4 ゲート実測（§28 差分適用後・すべて緑）

- `pytest tests -q` = **418 passed / 6 skipped**（§27 採用版の 417 + 本節 1）
- `ruff check` / `ruff format --check`（CI ピン 0.17.5）・`mypy`・
  `prettier --check`（MEMO・Plan）・`zizmor --offline .github`（CI ピン
  1.31.1）= No findings
- 変異テスト: §28.3 の BASH_ENV 削除 = 1 件 FAILED（復元で緑）

### 28.5 残件（§27.8 と同一 + 本節分）

- dev の CI 実走確認はユーザ指示時（次ターン）。確認対象: integration
  ×3 Windows セルの復緑（§27 修正 1・2 が効いていること）・native-test ×4
  維持緑・size-budget 10 本形状契約（§26 の pytest 化でローカル再現済み）。
- §25.7 / §27 と同じく、native.yml 冒頭コメントの "gates the ARM64 host
  triple" 文言は次回ワークフロー編集時に精密化する。

### 28.6 追差分: §27 の「rustc 不在」テストが CI ランナーの rustc で赤化（隔離性の修正）

§28.1 で採用した §27 修正 3 の回帰テスト
`test_arm64_windows_without_rustc_reports_instead_of_dying_silently` が、
**ci.yml の verify ジョブ（ubuntu）で赤**になりました（run `46992301061`
= 4a44238 の CI。§27 の検証は rustc の無いサンドボックスで実施されていた
ため局部緑）:

- 原因: `rustc_host=None` は「fake rustc を置かない」だけで、継承した PATH
  から本物の rustc が解決できることを防いでいません。GitHub の ubuntu
  ランナーは rustup の rustc を同梱しているため、`rustc -vV` が
  `host: x86_64-unknown-linux-gnu` を返し、台本の新診断
  「rustc not on PATH」ではなく旧形式の「rustc host reported …」が出て
  アサーションが外れました（job log で実測）。
- 修正: `rustc_host=None` のとき継承 PATH から **rustc を提供する
  ディレクトリを除去**（`rustc` / `rustc.exe` の存在で判定。python3 は
  台本の `PYTHON=` 探索に必要なため残す — cargo/bin と python の格納
  ディレクトリは分離しており、共存しない）。他の fake-toolchain
  テストは fakebin が PATH 先頭で実 rustc を影から守るため影響なし。
- 検証（CI 条件を局部で再現）: PATH に rustc を注入して実行 —
  修正後は全 42 件緑。変異テスト（フィルタを恒等変換に無効化）で
  同一条件で **2 件 FAILED**（= CI の赤を局部で再現）し、復元で緑。
  修正前の実装では rustc の無いサンドボックスではこの退化を検出不能
  （CI ランナーだけが判定場所）だった点も §28.3 と同型です。
- `pytest tests -q` = **418 passed / 6 skipped**（件数不変）。

## 29. セッション 2026-12-02（第 7）— §28.6 の隔離を関数へ格上げ（distro rustc ホストで台本が死ぬ件）と、§28.3 テストの同じ漏れ

> §28（c628ab4）push 後の dev を受け取った追精査。差分 2 件 — いずれも
> 「テストが想定する環境を PATH 操作だけで作る」ことの残った穴で、
> CI ランナーでは発火しない（rustc が `CARGO_HOME/bin` にあるため）
> が**開発者ホスト**で発火する類。

### 29.1 §28.6 の PATH フィルタが distro rustc ホストで台本ごと殺す

§28.6 は「rustc 不在」を再現するために**rustc を含む PATH ディレクトリを
丸ごと除去**した。GitHub ランナーでは rustc が `~/.cargo/bin` にあって
python3 は別ディレクトリなので成立するが、**ディストロの rustc
（`/usr/bin/rustc`）を持つホストでは /usr/bin ごと消える**ため、台本が
ガードに到達する前に必要ツールを失って死ぬ（実測:
`scripts/build-native.sh: line 64: dirname: command not found` →
`python3/python is required` — `REPO_ROOT` の dirname と PYTHON 探索が
両方 /usr/bin 由来のため）。これは「テストが主張したいこと（ARM64
ガードの rustc 不在診断）」と無関係な理由での赤化。

- 修正: PATH は**触らず**、BASH_ENV に `rustc() { return 127; }` を追加して
  rustc を「応答しない rustc」へ影から置き換える（§27 と同じ BASH_ENV
  機構の rustc 版）。`rustc -vV | sed …` は空の `rust_host` を返し、
  ガードの「rustc not on PATH, or it printed no host triple」アームが
  そのまま検証される。dirname / python3 / sed は全て PATH に残るため、
  どのホストでも台本は生きたままガードに到達する。
- 検証: rustc を「無し / /usr/local/bin（ランナー相当）/ /usr/bin +
  /usr/local/bin（distro 相当）」の 3 条件で注入して 42 件すべて緑。
  変異テスト 2 方向: (a) 台本の `|| true` を外す = 2 件 FAILED、
  (b) rustc の関数スタブを外す（rustc 注入下）= 2 件 FAILED —
  修正前（PATH フィルタ版）は条件 3 で 2 件 FAILED していた。

### 29.2 §28.3 の uname 順序テストも同じ漏れ（`shutil.which("uname")` の親ディレクトリを先頭に置く）

§28.3 は「本物の uname が PATH の先頭にある」ことを
`os.path.dirname(shutil.which("uname"))` を PATH 先頭へ置くことで再現した。
これも /usr/bin を丸ごと先頭に押し上げるため、distro rustc ホストでは
**本物の rustc が fakebin の fake aarch64 rustc より先に解決**され、
ARM64 ガードが発火してテストが失敗する（実測。主張は uname の順序なのに）。

- 修正: 本物の uname バイナリだけを `tmp_path/uname-first/` へコピーして
  その 1 ディレクトリを先頭に置く。順序の意味（実 uname が fake より前）
  は完全に保存され、同居ツールの漏れは構造的に消える。
- 検証: 変異（BASH_ENV を返さなくする）で Linux 上 FAILED = §28.3 の
  変異検出力は無傷。rustc 3 条件でも 42 件緑。

### 29.3 ゲート実測（本セッション、すべて緑）

`pytest tests -q` = **417 passed / 7 skipped**（sandbox は huggingface_hub
未導入のため 1 件余分に skip。CI 相当は 418/6）・`ruff check` /
`ruff format --check`（0.17.5 = CI ピン）・`mypy`・prettier（MEMO）。
GitHub Actions の追加設定は不要（§27.7 と同一結論）。CI 実走確認は
次ターン（ユーザ指示時）— §27 修正 1・2（Windows integration の復緑）が
最終検証。

### 29.4 追差分: §29.2 の「コピー」が macOS で chflags に弾かれる（run 46995241510 で実測）

§29.2 の初版は `shutil.copy2(real_uname, ahead_dir / "uname")` で実
バイナリを隔離ディレクトリへ複製した。macOS の integration セルで
`PermissionError: [Errno 1] Operation not permitted`（宛先パス）で赤化
（native run `46995241510` — Windows ×3 / linux ×2 / size-budget は
すべて緑で、§27 修正 1・2 の本命はこの run で**復緑を確認済み**）:

- 原因: `copy2` は `copystat` で出典のメタデータも複製する。macOS の
  `/usr/bin/uname` は SIP 保護（`SF_RESTRICTED` フラグ付き）で、その
  フラグを一時領域の自前ファイルへ `os.chflags` で写すことは一般ユーザー
  に許されない — サンドボックス（Linux）では再現しない、macOS 専用の
  経路。
- 修正: バイナリを複製せず、1 行の `exec` ラッパー
  （`#!/bin/sh` + `exec <real-uname> "$@"`）を隔離ディレクトリへ置く。
  順序の意味（実 uname が fake より前に応答する）は完全に保存され、
  メタデータ問題は構造的に消える。パスは `shlex.quote`（Windows の
  `C:\Program Files\...` にも対応）。
- 検証: 変異（BASH_ENV を返さなくする）で Linux 上 FAILED = §28.3 の
  変異検出力は無傷。rustc 注入 3 条件でも 42 件緑。

### 29.5 ゲート（§29.4 適用後・すべて緑）

`pytest tests -q` = 417 passed / 7 skipped（CI 相当 418/6）・ruff
0.17.5 check+format・mypy・prettier。次ターンの CI 実走確認では
**macos integration セルの復緑**を §27 修正 1・2 の Windows 復緑と並ぶ
確認対象とすること。

### 29.6 CI 実走（f4998cf — 3 workflow とも緑を確認済み）

§1.1 の規程（ユーザ指示時の確認）より早く、§29.4 の修正が macOS セルを
壊していないかの確認のため push 直後に実走を観測した:

| run           | workflow | head      | 結論    |
| ------------- | -------- | --------- | ------- |
| `46997738791` | native   | `f4998cf` | success |
| `46997738675` | CI       | `f4998cf` | success |
| `46997739115` | Security | `f4998cf` | success |

native は **全ジョブ緑**（native-test ×4・build ×4・abi3-import ×4・
abi3-import-windows-arm64 ×4・size-budget・fuzz-smoke・integration ×6
〔windows ×3 / linux ×2 / macos ×1〕・publish は dev なので skip）。
これが §22 以降の修正群を含む dev tip で初めて native が全体緑になった
run。§27.8 の「確認対象」はすべて達成済み:

- integration ×3 Windows セルの復緑（§27 修正 1・2）= run `46995241510`
  （f1c5116）で最初に緑、`46997738791` で維持。
- macos integration の復緑（§29.4）= `46997738791`。
- native-test ×4 の維持緑（§22 の clippy 件は §22 修正 1 で解消済み）。

残る未検証は §27.8 の fresh clone（ARM64 Windows 実機）のみ。

## 30. セッション 2026-12-03 — Phase 7 精査（第 8）: 検証器の ELF 二規則とビルド台本レシピの「変異生存」21 件を一掃

> §22〜§29 と同じ dev（clone 時 tip = `f4998cf`）の追精査。手法は同じ
> 「一次証跡 → 原因 → 最小差分」だが、今回は**変異テストを先に網羅実行**して
> 「テストが実際に何を捕捉しているか」を機械的に洗い出した（§1.2 の
> 「テストは mutation testing で捕捉力まで証明する」規程の再適用）。
> 結果、Phase 7 の配布ゲートに**生存変異 21 件**（＝ルールが空振り）が見つかり、
> 19 件を捕捉可能化、2 件は等価変異と判定した。実装側の修正は 1 件（CLI usage 経路）。
> 対象範囲は §22〜§29 と同一 = `Agent/Plan.md` 作業 1（Windows ARM64 配布）と
> その検証・テスト・CI 面。

### 30.1 起点: 変異テストの網羅実行

`scripts/verify_native_binary.py` / `scripts/build-native.sh` / `py/native.py` /
`scripts/bench/front/cross_check.py` の Phase 7 関連行に 40 余りの変異を 1 件ずつ
適用しては pytest を走らせ、復元した。**§22〜§29 が修正した箇所はすべて CAUGHT**
（closed tag 表・PE machine 表・flavour 依存フォワーダ・case-insensitive スキャン・
3 形式のトランケーションガード・ELF セーフティネットの幅・ローダーの
プロセス arch 判定・origin guard・handshake 失敗モジュールの退避・floor 定数・
cross_check の写像一致 — 14 件）。生存したのは次の 2 領域だった。

| 領域                                                         | 生存変異                                                                                                                                                                                                                                                                                               |
| ------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `verify_native_binary.py` の ELF 二規則                      | libpython 禁止の無効化 / glibc 床比較の無効化 / `GLIBC_` フィルタの拡張 / `DT_NEEDED` 収集の無効化 / `SHT_GNU_VERNEED` 分岐の無効化 / CLI の `--glibc-floor` 値の握り潰し = **6 件**                                                                                                                   |
| `build-native.sh` のレシピ（引数検証と host ガードの**後**） | `wheel_arch` arm64→amd64 / GIL・ft・macOS の wheel glob 緩和 / `GLIBC_FLOOR` 2.28→2.34 / triple から床を落とす / linux・windows の ft 排他フラグ削除 / linux・macOS の ft 出力名 / linux・windows の ft タグディレクトリ / Windows 出力名 `.pyd`→`.abi3.pyd` / 5 MiB 予算 / macOS fat 倍額 = **11 件** |

### 30.2 本命 1: 検証器の ELF 二規則（libpython 禁止・glibc 床）が完全に空振りだった

`native.yml` の「Verify the four linux containers」ステップは §23.4 が
**`readelf -V` が表示だけで何も断言しない**ことを理由に追加したもので、
「versioned libpython を DT_NEEDED に持たない（abi3 の約束）」と
「最大参照 GLIBC ≤ 2.28」を断言する唯一の場所である。ところが:

- 合成的 ELF フィクスチャ `_minimal_elf64()` は**セクションテーブルを持たない**
  （`e_shoff = e_shnum = 0`）ため、`.dynamic` / `.gnu.version_r` の走査が
  **一度も走らない**。テストが到達するのは `e_machine` だけだった。
- 実成果物 4 本は**正常**なので、positive テストは「規則が動く」ことと
  「規則が削除されている」ことを区別できない。
- 結果、上記 6 変異（規則の削除を含む）がすべて緑のまま生存した。
  テストモジュールの docstring は「the libpython ban, the glibc floor」を
  カバレッジとして挙げていたが、実体は伴っていなかった。

**修正（テストのみ）**: `tests/test_verify_native_binary.py` に
`_elf64_dynamic()` ビルダー（`.dynstr` / `.dynamic` / `.gnu.version_r` を
`sh_link` で結んだ合成 ELF64。`Elf64_Verneed` 16 B / `Elf64_Vernaux` 16 B の
`vn_next` / `vna_next` チェーンを実装）と `TestElfAbi3Promises` 10 テスト +
CLI 3 テストを追加:

- libpython 禁止は**前置詞規則**であること（`libpython3.12.so.1.0` /
  `libpython3.15t.so.1.0` / 版なし `libpython3.so` の 3 形すべて不合格）,
- `DT_NULL` 以降のエントリは依存ではないこと（ELF gABI）,
- 床ちょうどは合格 / 超過は不合格 / **床はパラメータ**（同じバイトが 2.34 で合格）,
- 版順序が**数値**であること（`GLIBC_2.9` と `GLIBC_2.34` の最大は 2.34。
  辞書順なら 2.9 を拾って合格してしまう）,
- `GCC_*` / `GLIBCXX_*` は glibc 床を縛らないこと（数値上は 2.28 を超える）,
- **`vn_next` チェーンを最後まで辿る**こと（2 番目の Verneed にある 2.34 を検出）,
- aarch64 / abi3t タグでも同じ二規則が効くこと,
- CLI 経由（CI が実行する形）で `--glibc-floor` が**判定を変える**ことと
  libpython 参照が exit 1 になること。

**変異検証**: 生存 6 件 → **全 6 件 CAUGHT**。追加で
`DT_NULL` break 削除 / `vn_next` 常時 break / `vna_next` 常時 break /
`_glibc_key` の辞書順化 / libpython 禁止の版付き限定化の 5 変異も**全 CAUGHT**。

### 30.3 本命 2: `build-native.sh` の「レシピ」が無テストだった

`tests/test_build_native_script.py` は引数ゲート・host ガード・dispatcher の
`case` 行を固定しているが、**dispatcher が実際に何をするか**は未検証だった。
とくに危険なのは Windows で、GIL と abi3t が同名 `mm_core.pyd` を共有するため
**ディレクトリ名だけが両者を分ける**（§23.2 が publish 台本を pytest 化した理由
そのもの）。`tag="windows-${arch}t"` を `windows-${arch}` に変えても、
`mm_core.pyd` を `mm_core.abi3.pyd`（Windows の `EXTENSION_SUFFIXES` に無い名前）に
変えても、ft ビルドから `--no-default-features` を落としても、すべて緑だった。

**修正（テストのみ）**: `tests/test_build_native_recipe.py`（新規 19 テスト）。
**使い捨てのレポジトリ複製**（`tmp_path/repo/scripts/build-native.sh` +
`native/`）に対して偽ツールチェインで台本を実行する。台本は全パスを自身の
位置から導出するため、**コミット済み `native-bin/` には一切書き込まない**。

- 偽 `cargo` は argv を記録し `target/<triple>/release/libmm_core.so` を生成
  → linux 4 ターゲットで **triple の glibc 床**・`-p mm-core`・
  ft の排他 feature セット（`--no-default-features --features extension-module,ft`）
  ・出力ディレクトリとファイル名・`--pgo` の RUSTFLAGS 伝播を固定。
- 偽 `maturin` は**本物の wheel 配置**（`mm_core/__init__.py` +
  `mm_core/mm_core.<suffix>`）で wheel を生成し、さらに**囮 wheel**
  （別 flavour・別アーキテクチャ）を**より新しい mtime** で置く。
  よって glob の緩和やアーキテクチャ取り違えは `ls -t | head -1` が囮を
  選ぶことで検出される（展開されたバイトの先頭に出自が入っている）。
- 偽 `lipo`（`-info` / `-thin`）と偽 `rustup` も用意。後者は CI ランナーの
  本物の rustup が**ネットワークアクセスを始めない**ために必須。
- `uname` は §27 と同じ **`$BASH_ENV` シェル関数**（Git Bash の git-wrapper が
  PATH 先頭に本物を追加するため、PATH 偽装では Windows で必ず負ける）。
- 5 MiB 予算（ちょうど / +1 B / `--size-gate` 無し）と macOS の
  **fat 倍額 10 MB + per-slice 5 MB**（6 MiB fat は合格・12 MiB fat は
  x86_64 スライスで不合格）も実挙動で固定。

**一次証跡（推測禁止の遵守）**: 偽 maturin の wheel 名・配置は実測に基づく。
CI ピン **maturin 1.15.0** を本ワークスペースで実行し、
`mm_core-0.4.0-cp312-abi3-manylinux_2_34_x86_64.whl` が
`mm_core/__init__.py` + `mm_core/mm_core.abi3.so` を含むことを確認
（＝ `extract_from_wheel` の `"/" in n` フィルタは**正しい**。バグではない）。
abi3t の圧縮 ABI タグ `abi3.abi3t` は maturin `src/target/wheel_tag.rs` と
Plan §3.7 が記録した ARM64 実 wheel 名 `mm_core-0.4.0-cp315-abi3.abi3t-win_arm64.whl`
の両方が根拠。macOS の platform tag は版番号部を台本の glob が `*` で
吸収するため、`_universal2` サフィックス形状のみを契約として扱った。

**変異検証**: 生存 11 件 → **9 件 CAUGHT**、残り 2 件は**等価変異**
（ft glob の `abi3t` トークンを外す変異。abi3 wheel はフロア `cp312` で
タグ付けされ `cp315-abi3` は生成されないため、`cp315*` と `cp315*abi3t*` は
同じ 1 本を選ぶ）。§30.1 の表の残り 4 件（`wheel_arch`・`GLIBC_FLOOR`・
linux ft 排他・linux ft 出力名）も**全 CAUGHT**。

### 30.4 実装修正: 値取りフラグの取り忘れが usage エラーではなく unbound variable で死ぬ

`scripts/build-native.sh --target`（値なし）は `TARGET="$2"` が `set -u` に
触れて **`line 87: $2: unbound variable` / exit 1** で死んでいた（実測）。
`--pgo` も同じ。他の不正起動はすべて exit 2 + 読めるメッセージなので、
§25.3 が `verify_native_binary.py` の `--glibc-floor` で直したのと**同一の
usage-error-vs-crash 不整合**である。

- 修正: 両フラグに `[[ $# -ge 2 ]] || { echo "missing value for …" >&2; exit 2; }`
  を追加（2 行ずつ）。正常系の parsing は無変更。
- 回帰テスト `test_a_dangling_value_taking_flag_is_a_usage_error`（2 パラメータ）。
  変異（ガード削除）で**各 1 件 FAILED** を確認。

### 30.5 精査して「修正しない」と判断した箇所（誤修正防止の記録）

- **fat Mach-O のスライス実体範囲**: `check_macho` は arch テーブルの範囲までを
  検査し、各スライスの `offset + size` が EOF 内かは見ない。よって
  「テーブルは無傷だが実体が途中切れ」の universal2 は合格する。ただし
  (a) 検証器は 3 形式すべてで**ヘッダレベル検査**という設計（ELF もセクション
  実体の範囲は検査しない）、(b) 既存の合成フィクスチャは**ヘッダのみ**で
  `test_valid_containers_are_unaffected_by_the_guards` がその契約を明示的に
  固定している、(c) 実害経路は macOS ビルドジョブの直後（同一ジョブ内の
  成果物）で truncation は起きにくい。**設計変更**にあたるため今回は見送り、
  既存契約を維持した（§25.5 と同じ判断の枠組み）。
- **`native.yml` の「Verify the glibc floor」ステップ**:
  `max=$(readelf -V … | grep -oE … | sort | tail -1)` は grep 不一致（GLIBC 参照
  ゼロ）で pipefail により代入が失敗し、`${max:-none}` の診断に到達しない。
  ただし出荷構成は zigbuild glibc なので**常に GLIBC 参照を持つ**＝到達不能。
  修正すると native.yml の行が動き、zizmor の行スコープ ignore 13 件の
  再ポイントと機械比較テストの更新という連鎖を誘発する（§25.5 と同じ权衡）。
  実害ゼロのため見送り。
- **`integration` の「Stage the artifact under its platform tag」**:
  台本単体の pytest は無いが、直後に `[ -f "<tag>/<need>" ]` の自己検査と
  「Import smoke」ステップが続き、誤ステージは**そのジョブで即赤**になる
  （size-budget のような fail-open 方向ではない）。§26.3 が size-budget を
  pytest 化した根拠（唯一のハードゲートが無テスト）には該当しない。
  **2026-12-03（第 9 精査）での訂正**: この判断は誤りでした。main / PR の
  チェックアウトは `native-bin/<tag>/` に**前回リリースの committed バイナリ**を
  持つため、`[ -f ]` は「この run の成果物が届いたか」を区別できず、当該 flavour が
  artifact から欠けていても**緑のまま stale bytes を測る**（合成ツリーで実測:
  GIL 側だけを staging に置き committed の abi3t を残すと exit 0）。
  §31.1 が `rm -f` 1 行で閉じ、台本を pytest 化しました。「Import smoke」も
  committed バイナリで通ってしまうため、後段でも検出できません。
- **`py/native.py` の Windows 判定**: §23 の実装を一次資料で再確認した。
  Linaro の Windows On Arm 文書（Identify CPU architecture）は
  「x64 バイナリでは常に `AMD64`、arm64 バイナリでは常に `ARM64`」と明記し、
  `PROCESSOR_ARCHITEW6432` は 32bit プロセスにのみ存在する。
  よって `PROCESSOR_ARCHITECTURE` 第一・`sysconfig.get_platform()` 第二・
  x86/ARM64EC は fail-closed という現行実装は正しく、**新たなバグなし**。
- **10 タグ集合の 7 か所一致**（§26.4 の再実行）: loader / build-native.sh の
  case 表 / 検証器の closed 表 / native.yml の publish staging・size-budget・
  verify-all-ten / `test_publish_staging.py`・`test_size_budget.py`・
  `test_verify_native_binary.py` の表 — **すべて完全一致**（機械比較）。
- **`SECURITY.md`**: Scope 節はプラットフォーム非依存の記述で、Windows ARM64 を
  列挙していない（Plan §3.5 の「必要なら」に該当しない）＝変更不要。

### 30.6 ゲート実測（本セッション、すべて緑）

- `pytest tests -q` = **454 passed / 5 skipped**（開始時 419/5。+35 =
  検証器 14 + レシピ 19 + CLI 2）。skip は torch 有無と未公開 ARM64 成果物 4 本。
- **成果物なしモード**（§1.2 の両モード規程 = `mm_core.abi3.so` を退避）でも
  **316 passed / 141 skipped** で全緑。
- `ruff check` / `ruff format --check`（**CI ピン 0.17.5**）・`mypy`（16 ファイル 0 件）
- `pnpm format:check`（prettier 3.10.1 + tailwind plugin の完全依存ツリー）= 緑
- `bash -n scripts/build-native.sh`
- `cargo fmt --all -- --check` / `cargo clippy --workspace --all-targets
--all-features -- -D warnings` / `cargo test --workspace --exclude mm-core`
  （**rustc 1.100.1 = CI と同一**）= すべて緑
- `actionlint 1.7.7` = 既知の `windows-11-vs2026-arm` ラベル FP のみ
- `zizmor --offline .github`（**CI ピン 1.31.1**）= No findings（15 ignored /
  48 suppressed）。**native.yml は 1 行も変更していない**ため行スコープ
  ignore は無修正（§22 の機械比較テストが守る）。

### 30.7 GitHub Actions のセッティング

**追加の設定は不要**（§25.6 / §26.6 / §27.7 / §29.3 と同一結論）。本セッションの
追加は pytest のみで、新規依存・コンパイラ・ネットワークを一切要求しない。
`ci.yml` の verify（ubuntu・成果物なし）と `native.yml` の integration 6 セル /
native-build-linux のローダーテストが既存トリガー（push: [main, dev]）で
自動的に実行する。偽ツールは `#!/bin/sh` + 当インタプリタ exec なので
Linux / macOS（bash 3.2）/ Windows（Git Bash）のいずれでも動く形にしてある。

### 30.8 dev ブランチの再作成（作業中の外部変化）

精査作業中にリモートが変わった: ユーザが **PR #141（dev→main）をマージ**し、
GitHub 本体の `delete_branch_on_merge` 設定が **head ブランチ `dev` を自動削除**
した（`git ls-remote --heads` で main のみを確認）。`branch-cleanup.yml` は
`main|dev` をスキップリストで保護しているが、GitHub 本体の自動削除には
その保護が及ばない — 今後も dev→main マージのたびに同じことが起きる。

対処（§1.2 の「main→dev の逆方向マージは絶対に禁止」を厳守）:

- main 側の新規コミットは `58634b7`（MEMO §29.6 の docs のみ）+ マージコミット
  `145fdc8`。**`58634b7` はマージ時の dev tip そのもの**なので、main を
  マージし直す必要はない。
- 本セッションのコミットを `git rebase --onto 58634b7 f4998cf dev` で
  **旧 dev の続き**として積み直した（main の publish bot 成果物は dev に
  一切入っていない。`f6b026c` が dev の祖先でないことを機械確認済み）。
- その状態で dev を push し、ブランチを再作成した。

### 30.9 残件

- **§29.6 により `f4998cf` の CI 3 workflow 全緑は確認済み**（native は
  §22 以降初めて全ジョブ緑）。したがって残る実走確認は**本セッションの
  3 コミット分**のみ（ユーザ指示時 = §1.1 の規程）。確認対象 = 新テスト 35 件が
  ubuntu / Windows ×3 / macOS の全セルで緑になること（とくに偽ツール
  チェインの Windows / macOS 挙動）。
- fresh clone での ARM64 import は引き続き実機が無いため未検証（§24.5 と同一
  条件 — CI の `abi3-import-windows-arm64` を代替根拠とする）。
- native.yml 冒頭コメントの "gates the ARM64 host triple" 文言（§25.5）は
  次回ワークフロー編集時に併せて精密化する（今回は native.yml 無変更）。
- **dev の自動削除対策**（§30.8）は今回未実施。リポジトリ設定
  `delete_branch_on_merge` を OFF にするか、マージ後に dev を再作成する運用を
  ユーザと合意する必要がある（設定変更はユーザ専任の領域）。

## 31. セッション 2026-12-03（第 9 精査）— §30 との統合、統合ステージングの鮮度 fail-open・abi3-import の flavour 未断言

> §30（`54b5915`）と**同じ dev tip（`f4998cf`）を独立に精査した並行セッション**の
> 統合記録。§23 / §26 / §27 / §28 の前例に従い、push 済みの §30 を**全面的に採用**し、
> 自側の重複修正は破棄して、本セッションだけの差分を積み直した。
> 手法は §30 と同じ「変異プローブを先に網羅実行」だが、対象の重心を
> **native.yml の CI 台本そのもの**（ステージング / 断言 heredoc）に置いた点が違う。

### 31.0 統合の内容（自コミット破棄の根拠）

- **`build-native.sh` の値取りフラグ取り忘れ**（自側 F1）は §30.4 と同一の修正だった。
  メッセージ文言まで含めて §30 側（`missing value for --target`）を採用し、
  自側の実装と回帰 4 テストは破棄。
- **Windows ビルドレイアウトの実行テスト**（自側: 偽 maturin + 隔離 repo root で
  4 Windows ターゲット）は、§30.3 の `tests/test_build_native_recipe.py`
  （10 ターゲット全部 + cargo/maturin argv + glibc 床 + ft 排他 + **囮 wheel** +
  サイズ予算）の**真部分集合**だったため破棄し、§30 側を採用。
- 採用版で全ゲートを再実行して緑を確認（下記 §31.6）。`f4998cf` が
  `origin/dev` の祖先であることを機械確認したうえで rebase 統合した
  （main の publish bot 成果物は dev に一切入れていない — §1.2 の逆方向マージ禁止）。

### 31.1 本命 1: integration のステージング検査が「コミット済みバイナリ」で合格していた（§30.5 の判断の訂正）

§30.5 は「`[ -f "<tag>/<need>" ]` の自己検査と Import smoke が続くので fail-open では
ない」と判断したが、**これは誤り**（実測で反証）:

- main / PR のチェックアウトは `native/native-bin/<tag>/` に**前回リリースの committed
  バイナリ**を持つ（`publish-native-bin` が main で 10 本をコミットする）。
- したがって `[ -f ]` は「この run の artifact がその flavour を運んできたか」を
  区別できない。合成ツリーで実測: staging に `windows-arm64/mm_core.pyd` だけを置き、
  `windows-arm64t/mm_core.pyd` は committed として残すと **exit 0**。
  後段の「Import smoke」も committed バイナリで通るため、ジョブ全体が
  **緑のまま stale bytes を測る**。
- ステップ自身のコメントは「this cell must test what THIS run built」と契約を明記
  しており、実装がその契約を満たしていなかった（§22 修正 2 / §24.1 と同じ fail-open 族）。

**修正**: `need` を決める `case` をマージループの**前**へ移し、`rm -f "<tag>/$need"` を
1 行追加。committed コピーは必ず消えるので、ステージングが届かなければ red になる。
正常系（4 build job の upload はすべて該当 tag を含む）は不変。

**恒久テスト**: `tests/test_integration_staging.py`（新規 9 テスト）。publish staging /
size-budget と同じ「唯一の書き手を実行する」方式 — YAML からステップ名で抽出し、
`bash --noprofile --norc -e -o pipefail`（`shell: bash` の実形）で合成ツリーに対して実行:

- 正常（`<tag>/` ディレクトリ形 / LCA で剥離した裸ファイル形）、
- flavour 欠落 → red かつ stale コピーも残さない、
- **非空の committed ディレクトリとの FILE 単位マージ（run #98 の回帰）**、
- Windows のファイル名契約（`case` の windows アームが `*t` より先であること）。

**変異 4 件すべて CAUGHT**（鮮度ガード削除 / 存在検査削除 / `case` アーム順序入れ替え /
ディレクトリ丸ごと mv）。

### 31.2 本命 2: abi3-import の free-threaded セルが flavour を断言していなかった

abi3t 成果物は 3.15 の **GIL / フリースレッド両方**でロードできる（PEP 803 の要点）。
したがって import 成功は「どちらかの 3.15 がロードした」しか証明せず、FT セルに GIL
解釈系が入っても緑になる = load table の FT 列が未証明のままだった。同じ workflow の
build ジョブ 4 箇所の dual-flavour smoke は `assert not sys._is_gil_enabled()` を持って
いるのに、`abi3-import` / `abi3-import-windows-arm64` の 8 セルだけが持っていなかった。

- 修正: `env: EXPECT_FREE_THREADED: ${{ matrix.freethreaded }}`（zizmor の
  template-injection 方針どおり env バインディング）+ `assert (not gil) == expect_ft`。
- 恒久テスト: 実 heredoc をスタブ `mm_core` に対して実行し、matrix 相当の env で
  一致 / 不一致の両方向を固定。期待値は**実ホストの flavour から導出**するので、
  GIL セルと ubuntu 3.15t integration セルの双方で成立する。
- 変異 2 件（断言削除 / env を `"false"` に固定）CAUGHT。

### 31.3 検証器の `--glibc-floor` 前方一致が typo を飲み込んでゲートを緩めていた

`a.startswith("--glibc-floor")` は **`--glibc-floorXYZ=2.99` を floor として受理**し、
ゲートの上限を黙って 2.99 へ引き上げる（fail-open。§22 の DLL スキャンや §25.2 の
case-blindness と同じ「規則が発火できない」族）。CI の全ステップは既定床を使うため
現実害は無いが、演算子の typo が**検査を弱める向き**に倒れる設計は放置しない。

- 修正: `--glibc-floor` / `--glibc-floor=` の**完全一致 2 形のみ**受理。他は positional
  経由で usage error（exit 2）= fail-closed。
- 回帰 3 テスト、変異（前方一致へ戻す）CAUGHT。

### 31.4 テストが甘かった箇所（変異プローブで機械的に特定した 2 件）

- **ARM64 解釈系断言 3 箇所は文字列ピンしか無かった**:
  `test_windows_arm64_jobs_assert_the_interpreter_platform` は部分文字列の存在しか
  見ていないため、`!= "win-arm64"` を `not in ("win-arm64", "win-amd64")` に緩めても
  全緑（§24.1 が実装側で直した「恒真に近い断言」が、テスト側で再発していた）。
  → 3 ジョブの heredoc を抽出して **7 信号構成で実行**（21 テスト）。
  **process arch アーム単独を捕めるには「2 信号が食い違う」ケース
  （env=AMD64 × build=win-arm64）が要る**ことも実測で判明し追加した
  （env と sysconfig が一致するケースだけでは sysconfig 側が先に落としてしまう）。
  変異 3 件（win-amd64 受理 / process arch アーム削除 / hardware アーム削除）全 CAUGHT。
- **loader の `.strip()` が無ピン**: 空白入り `PROCESSOR_ARCHITECTURE` の写像 2 行と
  「空白のみ = 未設定扱い」3 ケースを追加。変異 CAUGHT。

> **変異プローブの手法メモ（今回の実測）**: 同一長の変異を同一秒内に復元すると
> ソースの (mtime, size) が一致し、CPython が**変異済み `.pyc` を再利用**して以降の
> 実行が幻の失敗を出す（実際に 14 件の偽 FAILED を観測）。プローブは
> `PYTHONDONTWRITEBYTECODE=1` + 実行前の `__pycache__` 削除を必須とすること。

### 31.5 精査して「修正しない」と判断した箇所 / 文言のみの訂正

- **size-budget の `-ne 1` → `-lt 1`** は**等価変異**: 10 本カウントゲートと併せると
  「同一 tag が 2 hit かつ総数 10」は構成不能（10 tag 各 ≥1 で 1 つが 2 なら総数 ≥11）。
  テスト追加は不要と判断した。
- **`cross_check.py` が flavour（`<tag>t`）を考慮しない件**は §25.5 の判断を踏襲
  （GIL 専用写像・設計どおり）。ただし docstring の「Windows ARM64 integration セルが
  cross-check を必要とする」は事実誤りだった — 当該 step は `0ca9847` 以来
  `if: matrix.tag == 'linux-x86_64'` で ubuntu GIL 限定であり、ARM64 セルでは一度も
  走っていない（`git log -S` で確認）。**文言のみ**実態へ修正（写像の完全性は
  loader との機械一致テストが守る、という正しい理由に置換）。
- **native.yml 冒頭の "gates the ARM64 host triple"**（§25.5 / §27.8 / §28.5 / §30.9 が
  「次回ワークフロー編集時に」と繰り延べた件）は、今回ワークフローを編集したので
  同時修正した。行数は 2→2 で不変。
- **`tests/test_size_budget.py` のシェル起動が CI と不一致**: GitHub 公式 docs
  （workflow-syntax）で実確認 — **`shell:` 未指定の `run` は `bash -e {0}`
  （pipefail 無し）**、`shell: bash` が `bash --noprofile --norc -eo pipefail {0}`。
  当該 step は shell 未指定なので、`-e -o pipefail` で実行し「GitHub の既定シェルと
  同じ」と書いていたのは誤り。CI より厳しいだけで偽緑は生まないが忠実性が無いため、
  `bash --noprofile --norc -e` に合わせてコメントを訂正した（7 テストは不変で緑）。
- **10 タグ集合の多箇所一致**（§26.4 / §30.5 の再々実行）: loader / build-native.sh の
  case 表 / 検証器の closed 表 / native.yml の publish staging・size-budget・
  verify-all-ten・4 build job の upload path / 各テストの表 — **すべて完全一致**。

### 31.6 ゲート実測（統合後、すべて緑）

- `pytest tests -q` = **491 passed / 5 skipped**（§30 採用版の 454/5 + 本節 37）。
  **成果物なしモード**（§1.2 の両モード規程）= **355 passed / 141 skipped**。
- `ruff check` / `ruff format --check`（**CI ピン 0.17.5**）・`mypy`（16 ファイル 0 件）
- `pnpm exec prettier --check .`（`pnpm install --frozen-lockfile` 後の完全依存ツリー）
- `pnpm typecheck` / `pnpm lint` / `pnpm fallow:dead` / `pnpm fallow:dupes`（すべて exit 0）
- `pnpm build` = バンドル byte 同一（`web/version.yaml` の build_time のみ動く →
  §24.4 の前例に倣い `web/` は復元・未変更）
- dependency-cruiser（Node 22.22.2 を /tmp へ展開 — §2.2 手順 5）= 0 violations
- `zizmor --offline .github`（**CI ピン 1.31.1**）= No findings（15 ignored / 49 suppressed）。
  行スコープ ignore は +24 行 / +7 行の 2 段で再導出し、機械ピンが両方のズレを即検出。
- `actionlint` 1.7.7 = 既知の `windows-11-vs2026-arm` runner-label FP 5 件のみ、
  `shellcheck` 0.10.0 = 既存の意図的警告（SC2054 の cargo feature カンマ /
  SC2086 のグロブ）のみ、`bash -n scripts/build-native.sh` 緑
- 変異テスト: 本セッションの修正・追加箇所に対する **16 変異すべて CAUGHT**
  （別に等価変異 1 件を §31.5 で判定）。

### 31.7 GitHub Actions のセッティング

**追加の設定は不要**（§25.6 / §26.6 / §27.7 / §29.3 / §30.7 と同一結論）。本セッションの
変更はワークフロー断言 2・ステージング 1・検証器 1・テスト 4 ファイルで、ジョブ構成も
trigger も不変。dev push で ci.yml / native.yml / security.yml が自動起動する。
新規テストの追加依存は `pyyaml` のみで、ci.yml / native.yml の pytest セルに既に導入済み。
実走結果の確認は §1.1 の規程どおり**次ターン（ユーザ指示時）**。

### 31.8 残件

- **§29.6 により `f4998cf` の CI 3 workflow 全緑は確認済み**。残る実走確認は
  §30 の 3 コミット + 本節分（ユーザ指示時）。本節の確認対象:
  integration 全 6 セルが新しい鮮度ガード下で緑であること、abi3-import 8 セルの
  flavour 断言が緑であること、新規テスト（integration staging / ARM64 断言の実行 /
  flavour 断言の実行）が Windows・macOS セルでも緑であること。
- fresh clone での ARM64 import は実機が無いため未検証（§24.5 と同一条件 —
  CI の `abi3-import-windows-arm64` を代替根拠とする）。
- **dev の自動削除対策**（§30.8）は引き続きユーザ専任の設定領域。今回も
  push 前に `git fetch` で dev の存在を確認した（§1.2 の冒頭規程）。

## 32. セッション 2026-12-03（第 10）— §30 / §31 との統合と、native.yml の CI 契約・advisory ブランチ・content 分類の機械固定

> §30（`54b5915`）と §31（`4921758`）の**両方と同じ dev tip `f4998cf` を独立に
> 精査した並行セッション**の統合記録。§23 / §26 / §27 / §28 / §31.0 の前例どおり、
> push 時に remote dev へ着地していた両セッションの実装を**全面的に採用**し、
> 自側の重複は破棄して、ユニーク差分だけを積み直した。
> 手法は「変異テストを先に網羅実行して捕捉力を測る」（§1.2 の規程）。

### 32.0 統合の内容（自コミット破棄の根拠）

本セッションは 2 度 push を拒否され、そのたびに remote dev の先行コミットを
確認して付け替えた:

| 自側の差分                                           | 処理     | 採用した先行実装と根拠                                                                                                                                                                             |
| ---------------------------------------------------- | -------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `build-native.sh` の値なしフラグの `$# -ge 2` ガード | **破棄** | §30.4（`4517104`）が同一ガード・同一理由で実装済み                                                                                                                                                 |
| dangling フラグの回帰テスト                          | **破棄** | §30 の同名テストが同一                                                                                                                                                                             |
| 自前の wheel glob 挙動テスト（4 セル）               | **破棄** | §30.3 の `tests/test_build_native_recipe.py` が**上位互換**（10 ターゲット全レシピ・argv・triple の glibc 床・ft 排他・出力名・size 予算、偽 maturin が**より新しい mtime のデコイ wheel**を置く） |
| 自前の合成 ELF + `TestElfAbi3Contract`（11 セル）    | **破棄** | §30.2 の `_elf64_dynamic` + `TestElfAbi3Promises` が**上位互換**（DT_NULL 終端・`vn_next` チェーン・libpython の前置一致・aarch64t）                                                               |
| 「big-endian thin Mach-O は見送り」等の判断          | 踏襲     | §31.5 が独立に再検証して同じ結論                                                                                                                                                                   |

`git reset --hard origin/dev` のたびに **main→dev の逆流が無いことを機械確認**
（`git merge-base --is-ancestor origin/main HEAD` = false。§30.8 の dev 再作成
にも追従）。自側のユニーク差分（下記）はそのまま再適用した。

**採用版 `4921758` に対する変異実測（pristine worktree）= 59 変異中
43 CAUGHT / 16 SURVIVED**。生存 16 件はすべて **native.yml の CI 契約**と
**size-budget / publish の台本**に集中していた（§30 の対象は 4 スクリプト、
§31 の対象はステージング鮮度・flavour 断言・`--glibc-floor` の usage 経路で、
いずれもワークフローの**構造契約**は対象外）。以下が本セッションの差分。

### 32.1 差分 1: native.yml の Phase 7 構造契約が無ピン（新設 `tests/test_native_workflow_contract.py`、17 テスト）

**行数を変えない編集は zizmor の行番号テストも鳴らない**ため、CI 側の契約
退行が完全に素通りする（すべて pristine worktree で生存を実測）:

| 変異（行数不変）                                                | 意味                                                                                                                                                 |
| --------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- |
| `architecture: arm64` → `x64`（build / abi3-import の ARM64）   | x64 解釈系で「ARM64 実機」を名乗るセルになる                                                                                                         |
| integration の `arch: arm64` → `x64`                            | 同上（フル pytest が無関係な失敗の連鎖になり真因が読めない）                                                                                         |
| `windows-arm64t` 検証ステップを GIL 成果物へ向け直す            | **abi3t 成果物が一度も検証されない**（§22 の「空振り」族）                                                                                           |
| 検証タグの typo（`windows-arm64t` → `windows-arm64`）           | 同上                                                                                                                                                 |
| upload の `windows-arm64t` パスを GIL の重複に                  | 成果物 1 本が run から消える                                                                                                                         |
| `size-budget` の `needs` から ARM64 ビルドを削除                | 成果物未到着でサイズゲートが走る（競合）                                                                                                             |
| **linux `abi3-import` の 3.15 セルの tag を `linux-x86_64` に** | abi3t は 3.15 GIL でも読めるので import は成功し、**load table の abi3t 列が実証されない**（§31.2 の flavour 断言は解釈系を見るだけで tag を見ない） |
| integration の ARM64 セルの `artifact` を x64 上げ物に          | tag と_artifact_の対応が崩れる                                                                                                                       |
| **公式 zipnn 相互運用ゲートの `if:` を存在しない tag に**       | **恒久の互換性ゲート（§1.2）が一度も走らないまま job は緑**                                                                                          |
| torch クロスチェック / Rust↔TS wire クロスチェックの `if:` 同上 | 同型の silent disable                                                                                                                                |

追加したテスト:

1. **10 タグ集合の 8 か所機械一致**（§26.4 の手動確認を恒久化）—
   ローダーの実 `_base_platform_tag()` × flavour / `build-native.sh` の
   case 表 / 検証器の `_FORMAT_BY_BASE_TAG` / publish staging の `targets`
   dict（**AST リテラル読取り・exec しない**）/ size-budget の形状ループと
   ファイル名 map / integration staging の `need=` map / Phase 7 テスト
   5 モジュールの自テーブル（§30 の recipe 表を含む。行キーと tag 列の一致も）。
   shell の `case` は腕を解析して Python 側で先頭一致解決（`fnmatch`）。
2. **検証器呼び出しの tag↔path 一致** + **10 タグ全被覆** + 二重検証の検出
   （linux のループはヘッダの tag 列と `case` map から展開）。
3. **ARM64 セルの解釈系ピン**（ARM64 2 ジョブの全 setup-python、integration の
   ARM64 2 セル。**他セルは arch を持たない** = macos-latest は arm64 ホスト）。
4. **upload パス = 10 本ちょうど**（重複・余剰を検出）。
5. **下流 3 ジョブの `needs` = 4 ビルドジョブ**、abi3-import 2 系の `needs`。
6. **両 import 行列の (version, freethreaded, tag) 三つ組**を完全固定
   （3.12/3.14 × abi3、3.15 GIL/FT × abi3t）。
7. **integration 各セルの tag ↔ artifact ↔ os ↔ freethreaded の対応**。
8. **ubuntu GIL 専用 3 レッグの `if:` が「実在する GIL セル」に束縛されていること**
   （条件の文字列と、その tag が行列に存在することの両方を検査。
   レッグのリネーム・削除も検出）。
9. native.yml 中の全 `native/native-bin/<tag>/<file>` リテラルが出荷形状に適合。

### 32.2 差分 2: `size-budget` の 40 MB 目安ブランチが丸ごと無テスト

`::warning::` を `exit 1` に置き換えても全緑（実測）。§1.1 のユーザ決定
（**1 本 5 MiB がハード、合計 40 MB は advisory で run をブロックしない**）を
破る退行が素通りする状態。`test_the_total_guideline_is_advisory_not_a_gate`
を追加: 8×4 MiB + FAT 2×6 MiB = 44 MiB（per-binary は全て緑）で
**exit 0 + `::warning::` + job summary の `**OVER GUIDELINE** (> 40 MB by 10%)`**
と総バイト数まで固定。§31.4 が直した `_run` の起動形（`bash --noprofile
--norc -e`）をそのまま使う。

### 32.3 差分 3: `publish-native-bin` の検証リスト tests が空 + content 分類が未検証

- 旧 `test_the_step_still_verifies_all_ten_paths_after_staging` は
  `native/native-bin/<tag>/<name>` が **native.yml のどこかに存在するか**を
  見るだけで、ビルドジョブの upload / 検証ステップが全 10 本を言及しているため
  **常に真**。当該ステップのリストから 1 本を他タグの重複に置き換えても緑
  （実測）。→ ステップを YAML で名前抽出し `for f in …` の**リスト自体**を
  集合 + 件数で比較。さらに**台本を実行**する 3 テスト（正常 10 本 = exit 0 /
  1 本欠落 / 1 本 0 バイト = `test -s` が発火）を追加。
- **content 分類のフォールバック自体が未検証**: 既存の LCA テストは素の
  `.pyd` で先に落ちるため、ELF `e_machine` 写像
  `{0x3E: linux-x86_64, 0xB7: linux-aarch64}` を**入れ替えても全緑**（実測）。
  → POSIX 6 本を tag ディレクトリ無し・Windows 4 本を tag 付きで置いた
  「フォールバックが到達可能かつ完全」な配置で全 10 本をステージさせ、
  **各 tag に落ちたバイト**で写像を固定。未知 e_machine（RISC-V 0xF3）が
  推測されず fail-closed になることも追加。

### 32.4 小さな表記修正（実測で誤りと確認できたもののみ）

- `tests/test_distribution.py::test_publish_job_is_main_only` のコメント
  「all four platforms」→ 5 プラットフォーム × 2 flavour = 10 本
  （Phase 7 の 8→10 移行の取りこぼし、§27.5 と同種）。
- `ci.yml` の pytest ステップのコメント「On dev/PR checkouts no mm_core
  binary is committed, so the native-path tests skip here」は**事実誤り**。
  `git ls-files native/native-bin` の実測で dev は 8 本を追跡しており、
  ci.yml（ubuntu）でも artifact 依存テストは走る。実態（dev 8 本 / main 10 本、
  未追跡の ARM64 2 本のセルだけ skip）へ修正。**コメントのみ・挙動不変**。

### 32.5 精査して「修正しない」と判断した箇所（誤修正防止の記録）

- **`native.yml` は本セッションでは 1 行も変更していない**（§31 が編集した
  ため zizmor 行番号は §31 側で再ポイント済み。本セッションの追加は無修正で緑）。
- **`check_macho` の big-endian thin Mach-O**: 64bit big-endian Mach-O は現行
  出荷対象に存在せず、thin は universal2 のスライス検査で落ちる。実害ゼロ・
  判定方向を変えるリスクがあるため見送り（§31.5 と同一結論）。
- **`wheel="$(ls -t … | head -1)"` の glob 不一致**: ls 自身のエラーが glob 名を
  含むため §27.4 の「無言死」とは異なり診断可能。`|| true` は空文字列で後段を
  壊す方向なので触らない（§30.5 / §31.5 と同一結論）。
- **`native-bin/README.md` の debug ビルド手順と実 artifact テストの衝突**:
  手順どおり debug `.so` をコピーすると glibc 2.34+ / 76 MB のため実 artifact
  2 テストが落ちる（実測）。CI では worktree = コミット内容（integration は
  新ビルド成果物）なので判定は正しい。テストを `git show HEAD:` 読取りに変えると
  integration セルで**新成果物を検証しなくなる**（ゲート弱化）ため変更しない。
- **`py/native.py` / `cross_check.py`**: §30.1 / §31 が変異で捕捉済み。本セッション
  でも 5 変異（sysconfig 優先化 / machine 回帰 / FT floor の `>` 化 / ARM64EC 受理 /
  x86 受理）を再実行し全 CAUGHT。**新たなバグなし**。

### 32.6 ゲート実測（統合後・すべて緑）

- `pytest tests -q` = **514 passed / 5 skipped**（成果物あり。採用版
  `4921758` の 491/5 に本セッションの 23 テストを加えた数）。
  skip = dev 追跡成果物が `scan_diagnostics` 以前 1 / 未公開の Windows
  ARM64 成果物 4。
- **成果物なしモード**（§1.2 の両モード規程）= **368 passed / 151 skipped**。
- 単独実行（収集順依存の検出）: Phase 7 の 8 テストファイルすべて単独で緑。
- `ruff check` / `ruff format --check`（**CI ピン 0.17.5**）/ `mypy`（16 ファイル
  0 件）/ `pnpm typecheck` / `pnpm lint` / `pnpm exec prettier --check .`（全ツリー）。
- `cargo fmt --all -- --check` / `cargo clippy --workspace --all-targets
--all-features -- -D warnings` / `cargo test --workspace --exclude mm-core`
  （206 + 4 passed、rustc **1.100.1** = CI 同一）。
- `zizmor --offline .github`（**CI ピン 1.31.1**）= No findings
  (15 ignored, 49 suppressed)。`actionlint 1.7.7` = 既知の
  `windows-11-vs2026-arm` runner-label FP 5 件のみ。
- **変異テスト 59 件すべて CAUGHT**（採用版では 43/59、生存 16 件は
  §32.1–§32.3 の領域）。

### 32.7 GitHub Actions のセッティング

**追加の設定は不要**（§25.6 / §26.6 / §27.7 / §30.7 / §31.7 と同一結論）。
本セッションの変更はテスト + コメントのみで、ジョブ構成・トリガーは不変。
新設テストは `ci.yml`（ubuntu）と `native.yml` の integration 6 セル /
native-build-linux の pytest ステップで自動実行される。`pyyaml` は両
ワークフローの pytest セルに明示 install 済み（§26.3）なので依存は増えない。
実走結果の確認は §1.1 の規程どおり**次ターンのユーザ指示時**。

### 32.8 残件

- dev の CI 実走確認（§30 / §31 のコミット + 本セッション分・ユーザ指示待ち）。
  本節の確認対象 = 新設 `tests/test_native_workflow_contract.py` が
  ubuntu / Windows ×3 / macOS の全セルで緑になること（YAML 解析のみ・
  OS 依存なし）と、`test_publish_staging.py` の bash 実行 3 件が macOS セルでも
  走ること（`test -s` / `for f in` は POSIX・BSD 依存なし）。
- fresh clone での ARM64 import は引き続き実機が無いため未検証（§24.5 と
  同一条件 — CI の `abi3-import-windows-arm64` を代替根拠とする）。
- **dev の自動削除対策**（§30.8 / §30.9）は本セッションでも未実施
  （リポジトリ設定 = ユーザ専任領域）。

## 33. セッション 2026-12-03（第 11）— Windows ARM64 実ランナー赤化（3 件）の根因特定・修正とテスト穴 4 件の解消

> 対象 = dev tip `6fc643a`。開始時の GitHub Actions API 実測で、`4921758`（run
> `47007955657`）および `6fc643a`（run `47012874892`）の `native` ワークフローが
> **Windows ARM64 integration 2 セル（3.12 GIL / 3.15t）のみ赤**であった
> （他 24 ジョブ/セルおよび `CI` / `Security` はすべて緑）。一次ログと
> Windows on ARM64 のプロセス生成仕様に基づき、誤修正を排して最小差分で修正した。

### 33.1 本命: `test_the_arm64_interpreter_assertions_reject_an_x64_interpreter` が Windows ARM64 実ランナーで赤（§31.4 のテストバグ）

run `47012874892` のジョブ `143939822718`（3.15t）・`143939822791`（3.12 GIL）とも
`tests/test_distribution.py::test_the_arm64_interpreter_assertions_reject_an_x64_interpreter`
の `[signals-disagree-*]` 3 件が失敗:

- **一次ログの証跡**: テストは `env["PROCESSOR_ARCHITECTURE"] = "AMD64"` を渡して
  `[sys.executable, "-c", driver]`（ARM64 `python.exe`）を起動したが、子プロセス側の
  標準出力は `process arch: arm64; interpreter platform: win-arm64; native machine: arm64`
  で returncode 0 となった。
- **原因**: Windows on ARM64 の `CreateProcess`（カーネル / WOW64 層）は、親が
  設定した `PROCESSOR_ARCHITECTURE` を引き継がず、**子プロセスの PE イメージに
  合わせて `ARM64` / `AMD64` へ上書き**する（`x64` Windows のネイティブ `x64→x64`
  では上書きされないため `windows-latest` のみ緑だった）。その結果、`signals-disagree`
  の失敗だけでなく `no-env`（`None`）・`no-env-x64`（`None`）・`blank-env`（`""`）の
  3 系統も Windows ARM64 実機ではすべて `"ARM64"` で走っており、意図した信号が
  検証できていなかった。
- **修正（`tests/test_distribution.py`）**: `sysconfig.get_platform` /
  `platform.machine` のモックと同様に、`driver` 先頭の Python コード内で
  `os.environ.pop("PROCESSOR_ARCHITECTURE", None)` / `os.environ["PROCESSOR_ARCHITECTURE"] = ...`
  を設定する（`CreateProcess` 完了後の子プロセス内注入）。あわせて `proc.stdout` の
  `process arch: <expected>;` を断言し、未設定・空文字のケースでも本当に `(unset)` で
  通過したことを機械的に固定した。変異テスト（子プロセス内で `"ARM64"` へ強制上書き）で
  失敗を確認済み。

### 33.2 追加で解消した Phase 7 テストの穴 3 件 + gitignore 被覆 2 件

1. **`tests/test_native_loader.py::test_load_finds_prebuilt_and_handshakes` の Windows 常時スキップ**:
   ファイル名を `.abi3.so` / `.abi3t.so` 固定にしていたため、Windows（`mm_core.pyd`）では
   x64 / ARM64 / ARM64t すべての integration セルでスキップしていた。`os.name == "nt"` 時は
   `mm_core.pyd` を参照し、さらに `Path(core.__file__)` のファイル名と親ディレクトリ名
   （`<tag>`）の両方を `os.path.normcase` 付きで検証するよう修正。これで実バイナリの
   `native.load()`・`diagnostics()`・`freeThreaded` ハンドシェークが Windows ARM64
   GIL / FT でも実走する。
2. **`tests/test_native_workflow_contract.py::test_the_build_jobs_build_every_artifact_with_size_gate`（新設）**:
   `native.yml` の 4 ビルドジョブが呼び出す `scripts/build-native.sh --target <tag>`
   自体と `--size-gate` が未ピンだった（`main` や PR では前回リリースのバイナリが既に
   コミットされているため、`--target windows-arm64t` を `windows-arm64` へ取り違えても
   検証器・スモーク・アップロード・size-budget・publish がすべて旧バイナリで通り得る）。
   4 ビルドジョブの `--target`・`--size-gate`・重複なし・`abi3t` ビルドが Python 3.15
   セットアップ後に置かれていること、および Linux 検証ループ `loop_tags` の重複なしを
   追加固定した。変異 2 件（`windows-arm64t`→`windows-arm64` / `--size-gate` 削除）で
   CAUGHT を確認済み。
3. **`tests/test_publish_staging.py` の WSL `bash.exe` 誤選択防止**:
   `shutil.which("bash")` のみだった検証ステップ実行を、他のシェルテスト（`test_build_native_*.py` /
   `test_integration_staging.py` / `test_size_budget.py`）と同じ `_bash_executable()`
   （System32 の WSL ランチャー除外 + Git Bash 探索）へ統一した。
4. **`tests/test_distribution.py::test_every_shipped_binary_name_is_gitignored`**:
   8 本しか列挙されていなかった対象リストへ残り 2 本（`linux-aarch64` /
   `linux-x86_64t`）を追加し、10 本すべてを固定した。

### 33.3 ゲート実測（修正後・すべて緑）

- `pytest tests -q` = **515 passed / 5 skipped**（native 成果物あり・`+1` =
  `test_native_workflow_contract.py` 新規 1 件）。
  **成果物なしモード**（`mm_core.abi3.so` 退避）= **379 passed / 141 skipped**。
- `ruff check` / `ruff format --check` / `mypy`（16 ファイル 0 件）= すべて緑。
- フロントエンド: `pnpm typecheck` / `pnpm lint` / `pnpm format:check` /
  `pnpm fallow:dead` / `pnpm fallow:dupes` / `render-bench.mjs --cross-check` = すべて緑。
- `native.yml` は無変更（`zizmor.yml` の行スコープ 13 件は不変・整合テスト緑）。

### 33.4 GitHub Actions のセッティング

**追加の設定は不要**（ジョブ構成・トリガー不変）。本セッションの修正は `dev` へ push 済み。
CI 実走結果（特に `windows-11-vs2026-arm` integration 2 セルの復緑）の確認は §1.1 の規程どおり
**次ターンのユーザ指示時**に実施する。

## 34. 配布経路の再精査 — 成果物の鮮度、コンテナ検証、公開ゲート

起点は `dev` の `f65b9f4`。`README.md`、`Agent/` の 4 文書と関連する配布文書を読み、
Phase 7 の現行範囲（Windows ARM64 配布と共通のビルド・検証・公開経路）を照合した。
既存の Windows ローダーのプロセス arch 判定、ABI の下限、出荷本数、最適化の採否は変更しない。
`demo-assets/`、生成済みバンドル、出荷済みバイナリにも変更なし。

- **今回の wheel だけを使う**: 共有 `target/wheels/` から mtime で探す旧実装は、
  maturin が成功しても別アーキテクチャの wheel しか出さなかった場合に、前回の一致 wheel を
  成果物へコピーして exit 0 になった（ARM64 の abi3/abi3t と macOS で実台本を実行して再現）。
  ビルド専用の一時ディレクトリ内で ABI とアーキテクチャが一致する wheel を 1 本だけ要求し、
  0 件・複数件は失敗にした。macOS の `--size-gate` は両スライスの抽出を必須化。
  従来の `|| continue` は `lipo -thin` 失敗を握り潰し、個別サイズが不明なまま通していた。
  9 MiB の fat ファイルで片側だけ 6 MiB になる場合も、x86_64 / arm64 の両方向でテストする。
- **PE と fat Mach-O の判定を実体に結び付ける**: `main` の実 Windows ARM64 2 本は、
  PE シグネチャと machine だけ残して切り詰めても旧検証器では合格した。
  無関係な `python312.dll` 文字列を末尾に置くだけで、逆に不合格にもなった。
  PE32+ の通常・遅延インポートテーブルに基づいて ABI ごとの正しいフォワーダを必須にし、
  他の Python DLL を拒否する。macOS の実成果物 2 本もスライスを切り詰めると旧検証器で合格した。
  fat32/fat64 のスライス範囲、非重複、実ヘッダの CPU 型を検査する。
  根拠は [Microsoft の PE 形式](https://learn.microsoft.com/en-us/windows/win32/debug/pe-format) と
  [Apple の fat header 定義](https://github.com/apple/darwin-xnu/blob/main/EXTERNAL_HEADERS/mach-o/fat.h)。
- **公開は成果物検証の後**: 旧 `publish-native-bin` の `needs` は 4 ビルドのみで、
  `size-budget`、`integration`、両 ABI import 行列は公開と並行に実行され、失敗しても公開を止めなかった。
  全てを `needs` に加え、`main` push 限定のままにした。サイズ検査と統合ステージングでは
  0 バイトも拒否し、40 MiB 合計目安は従来どおり警告のみとする。
  サイズテストのツール検出は実行と同じ Bash 内で行い、Windows でも台本を LF で書く。

旧版で回帰を再現し、修正後は Linux x86_64 の再ビルド（glibc 最大 2.28）と、
公開済み ARM64 2 本を含む 10 本のコンテナ検証が通った。Linux のローカル pytest は
ホスト用再ビルド使用時 **545 passed**、ホスト用成果物なしで **404 passed / 141 skipped**。
公式 zipnn 0.5.4 との参照相互運用、Rust の check・fmt・clippy・215 テスト、
Ruff・mypy・Prettier・TypeScript・ESLint・Stylelint・dependency-cruiser・フロントの wire 照合、
ShellCheck（warning 以上）・actionlint・zizmor も確認した。

GitHub Actions は既存ワークフローの依存関係を修正した。新規トリガーやリポジトリ設定は不要。
本修正の Actions 実走結果と Windows/macOS の実機実行はこの時点で未確認。
Actions の結果照会はユーザーの依頼後に行う。

## 35. セッション 2026-12-03（第 12 精査）— §33 / §34 との統合、tsc クロスチェックの silent-skip fail-open とローダー origin guard の「拒否モジュール残留」

> §33（`f65b9f4`）/ §34（`79c3304` + `fa67c57`）と**同じ dev tip `6fc643a` を
> 独立に精査した並行セッション**の統合記録。§23 / §26 / §27 / §28 / §31.0 /
> §32.0 の前例どおり、push 済みの両セッションの実装を**全面的に採用**し、
> 自側の重複・時代遅れになった差分は破棄して、ユニーク差分だけを積み直した。
> 手法は「変異プローブの網羅先行」（§1.2 規程）。自側プローブ **148 件** +
> 採用版（§34 の新検証器・新ビルド台本）への独立再プローブ **16 件**を実施した。

### 35.0 統合の内容（自側差分の破棄と、採用版の独立検証）

**破棄した自側差分**（採用版が構造的に上位互換、または判断を覆されたもの）:

| 自側の差分                                                     | 処理         | 採用した先行実装と根拠                                                                                                                                                     |
| -------------------------------------------------------------- | ------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 偽 maturin への macOS 単一アーキ decoy 追加（glob 緩和の検出） | **破棄**     | §34 の `build_and_extract_wheel`（ビルド専用 mktemp ディレクトリ + 一致 wheel **1 本だけ**を要求）が staleness/glob 緩和を**構造的に**無効化。decoy は前提ごと消滅した     |
| 「`check_pe` はフォワーダの**存在**を要求しない — 見送り」判断 | **覆された** | §34 が PE32+ の実インポートテーブル（通常 + 遅延ロード）解析へ置換し、**存在を必須化**（`missing stable-ABI Python DLL import`）。自側の旧生バイトスキャン前提の判断は無効 |
| size-budget の `-f`→`-s`（空ファイル拒否）系の自側検討         | **採用済み** | §34（fa67c57）が integration ステージングと size-budget の両方に実装 + テスト済み                                                                                          |

**採用版（§34 実装）への独立変異プローブ 16 件 = 11 CAUGHT / 5 SURVIVED**。
生存 5 件のうち **4 件はテストの穴**（下記 35.3 で埋めた）、1 件（N20）は
等価変異と判定した（35.5）。CAUGHT 11 件には §34 が新設した規則の本体
（フォワーダ存在必須・遅延ロード slot 13・fat スライスの実ヘッダ照合・
範囲重複禁止・thin の endian 修正・unterminated import 表・wheel 1 本規則・
専用 wheel ディレクトリ・trap 清掃）がすべて含まれ、**§34 のテスト網は
主張どおりの捕捉力を持つことを独立に確認**した（§26.1 と同じ統合手順）。

### 35.1 本命 1（実装修正・CI fail-open）: tensor-tree クロスチェック leg が「静かな skip」で緑になっていた

- `render-bench.mjs --cross-check` はクロスチェックが**走らなかった**とき
  （`cross_check.py` が `{"skipped": …}` を返す、またはクラッシュして
  status ≠ 0 → `ran: false`）`gates.rustJsTreeIdentical = null` を記録し、
  `gates.passed` は `rustJsTreeIdentical !== false` しか見ないため**失敗しない**
  — ネイティブバイナリの無いローカルマシン向けの文書化された設計である
  （cross_check.py docstring: "the harness treats a skip as 'not run', never
  as a failure"）。
- ところが CI leg（integration ubuntu GIL セル = Rust↔TS wire クロスチェックの
  唯一の実行者）には「本当に走ったか」の事後断言が無かった。cross_check.py が
  skip する（`safetensors_tensor_tree` 欠落・harness import 失敗・bin_dir 空）か
  **クラッシュする**（フィクスチャで Rust 側が例外 → traceback → `ran: false`
  扱い）と、**恒久ゲートが一度も走らないまま leg は緑**になる — §32.1 が
  `if:` 差し替えに対して固定した silent-disable 族の「leg は走るが中身が
  空振り」形。step 自身のコメント（"a change to either side that breaks the
  fallback fails here"）とも乖離していた。
- 修正: レポートパスを `CROSSCHECK_JSON` env へ束縛し（断言が**同じファイル**を
  読むことの機械化 + 契約テストのクロスプラットフォーム実行のため）、node 実行後に
  `python3` heredoc で `gates.rustJsTreeIdentical is True` を断言。失敗時は
  `tensorTree.crossCheck`（skip 理由を含む）を出力して exit 1 する。
  render-bench 本体のローカル向け semantics（skip 非失敗）は**無変更** —
  CI セルだけを fail-closed にする最小差分。
- 一次検証（推測禁止の遵守）: 本サンドボックスで `render-bench.mjs
--cross-check`（小規模パラメータ・dev 追跡の linux-x86_64 成果物）を実走し、
  JSON の `gates.rustJsTreeIdentical: true` / `tensorTree.crossCheck.ran: true`
  を実測。**native.yml から YAML パースで抽出した断言 heredoc をその実
  レポートに対して実行し exit 0** まで確認した（フィールド名の机上確認ではない）。
- 恒久テスト: `test_the_cross_check_leg_fails_closed_on_a_silent_skip`
  （3 状態パラメータ: true → exit 0 / null（skip）→ 非 0 / false → 非 0。
  heredoc を実行する「唯一の書き手」方式 + `--cross-check` フラグ・
  `CROSSCHECK_JSON` 束縛・`--json-out "$CROSSCHECK_JSON"` の一致も固定）。
  変異 3 件（断言の無効化 `if False:` / `is not True` → `is False` への緩和 =
  null 受理 / `--json-out` の別ファイル差し替え）すべて CAUGHT。

### 35.2 本命 2（実装修正）: origin guard が「自分で import して拒否したモジュール」を sys.modules に残していた

- `py/native.py` の `load()` は「拒否したモジュールを sys.modules に残さない」
  不変条件を handshake 失敗分岐で実装・コメント明記していたが、**origin guard
  分岐には同じ保護が無かった**。同分岐のコメントは「既存の foreign モジュールは
  追い出さない（持ち主がいる）」場合だけを想定していたが、この分岐にはもう
  1 つの到達経路がある: bin_dir は sys.path へ **APPEND** されるため、path の
  **より前**に foreign な `mm_core`（ユーザが pip install した同名パッケージ等）
  があると `import_module` はそれを**新規に import し**、origin guard が拒否する
  — 拒否されたモジュールは `sys.modules["mm_core"]` に残り、以降の素の
  `import mm_core` が（guard を経由せずに）静かに拾う。handshake 分岐の
  コメントが警告している事故そのものが、隣の分岐で起きていた（接合部型
  ギャップ、§4.5）。bin_dir 内のモジュールファイルがディレクトリ外へ symlink
  されている経路（realpath 解決で拒否）でも同じ残留が起きた。
- 修正: import 前に `preexisting = sys.modules.get(_MODULE_NAME)` を採取し、
  origin 拒否時は **`preexisting is None`（＝この import が作った）のときだけ
  evict** する。既存 foreign モジュールは従来どおり無傷で残す（所有権は
  import した側 — 既存テスト `test_foreign_sys_modules_mm_core_is_rejected` が
  その向きを固定し続ける）。
- テスト: `test_an_origin_rejected_import_does_not_linger_in_sys_modules`
  （path 先頭の foreign `mm_core.py` → 拒否 + sys.modules クリーン）と
  `test_a_module_symlinked_out_of_the_bin_dir_is_rejected`（bin_dir 内 symlink
  が外部実体を指す構成 — **realpath 语义の固定**。origin guard を文字列
  prefix 比較（abspath/normcase のみ）へ簡略化する変異がこれまで生存していた。
  Windows は symlink 権限が無いため skip する設計）。変異 4 件（pop 削除 /
  無条件 pop〔foreign 退避の破壊〕/ realpath 除去 / prepend 化）すべて CAUGHT。

### 35.3 テスト捕捉力の穴埋め（自側プローブの生存 9 件 + 採用版プローブの生存 4 件 → 全件 CAUGHT を再実測）

自側 148 件プローブ（loader 37 / 検証器 31 / ビルド台本 35 / native.yml 41 /
cross_check 4）の生存分と、採用版再プローブの生存分への対処:

| 生存変異                                                                           | 意味                                                                                                                           | 穴埋め                                                                                                                                                                                                    |
| ---------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `"em64t"` 受理の削除（loader）                                                     | EM64T alias が fail-closed 化しても誰も気づかない                                                                              | `test_platform_tag_mapping` へ 2 ケース追加                                                                                                                                                               |
| `sys.path.append` → `insert(0)`                                                    | 文書化された優先順位決定の反転（origin guard 前提の汚染）                                                                      | `test_load_finds_prebuilt_and_handshakes` に「末尾への append」断言（§33.2 で同テストが Windows 対応化したあとの版へ再適用）                                                                              |
| `_attempted` ガード削除                                                            | 冪等性の喪失（全呼び出しで再プローブ。挙動はほぼ等価なので他テストは全員沈黙）                                                 | `test_load_is_idempotent_and_does_not_reimport`（import_module カウンタで「2 回目以降は import しない」を固定）                                                                                           |
| integration matrix の `python-version` 3.12→3.14                                   | abi3-py312 フロアの full-suite 証人が静かに消える                                                                              | `test_every_integration_cell_pins_its_interpreter_version`（6 セルの version を tag keyed で機械固定）                                                                                                    |
| upload artifact 名の衝突（native-bin-windows-arm64 → -windows）                    | producer/consumer 接合が無テスト（CI 実行時は赤だが pytest 契約は沈黙）                                                        | `test_artifact_names_have_one_producer_and_only_known_consumers`（4 producer の一意名・by-name consumer の実在・integration の artifact 列 = producer 集合・pattern download の全 producer 被覆 + merge） |
| ARM64 断言 step の `if:` を存在しない tag へ                                       | 解釈系断言の silent disable（§32.1 item 8 と同族・あちらは GIL 3 leg のみ固定だった）                                          | `test_the_integration_arm64_assertion_is_bound_to_exactly_the_arm64_cells`（prefix を実 matrix へ評価し「ちょうど ARM64 2 セルを選ぶ」ことまで機械判定。`'windows'` への拡大変異も CAUGHT）               |
| `extract_from_wheel` の `len(names) != 1` → `< 1`（**採用版でも生存**）            | wheel 内に同サフィックス成員が 2 つ来たとき zip 順先頭を**静かに出荷**                                                         | 偽 maturin に `MM_FAKE_DUPLICATE_EXT` ノブ + `test_a_wheel_with_two_matching_members_is_refused`（windows / macOS 2 セル。§34 の「wheel 1 本」規則は member レベルを覆わない）                            |
| fat slice の `offset < table_end` / `size < 32` サブガード削除（**採用版の生存**） | 4 B「スライス」で slice ヘッダ読みが EOF 越え → 素の traceback（JSON レポート契約違反）/ fat テーブル自身への slice エイリアス | `TestFatSliceRangeGuards` 4 セル（両 fat レイアウト × 両サブガード。`out of range` メッセージまで固定）                                                                                                   |
| delay-load descriptor の `dlattrRva != 1` ガード削除（**採用版の生存**）           | 旧式 offset-based 遅延記述子の name フィールドを RVA として誤読                                                                | `TestDelayImportDescriptorAttributes`（attr=0 に破壊した fixture で `RVA-based` 診断を固定）                                                                                                              |

加えて、変異が「CI 実行時は赤」でも pytest 契約が無ピンだった 2 接合を固定
（§1.2「接合部」規程 — 赤くなることと機械固定されていることは別である）:

- **api_version 4 者同期（§1.2）の第 4 者**: `abi3-import` /
  `abi3-import-windows-arm64` の heredoc `assert mm_core.api_version() == 6` を
  ローダーの `MIN/MAX_API_VERSION` へ機械束縛
  （`test_the_abi3_import_asserts_match_the_loader_api_range`。loader 側 (6,6) は
  test_dtypes、Rust 定数は lib.rs テストが固定済み = 4 者すべて機械化）。
  変異（`== 6` → `>= 5`）CAUGHT。
- **4 ビルドジョブの dual-flavour smoke**（linux / macOS / windows /
  windows-arm64）: `id: py315t` の `freethreaded: true`・`$PY315T` の env 束縛 =
  `steps.py315t.outputs.python-path`・FT leg の inline
  `assert not sys._is_gil_enabled()`・両 leg の
  `PYTHONPATH=native/native-bin/<tag>t` をジョブ毎に固定
  （`test_the_build_jobs_dual_flavour_smokes_assert_the_free_threaded_leg` 4 セル。
  §33.2 の build step ピンとは別の step 群）。**inline assert を削除すると
  `freethreaded` 反転も無言になる**（assert が唯一の運行時ヒューズ）ことを
  確認のうえ、変異 4 件（assert 削除 / freethreaded 反転 / env 束縛差し替え /
  FT leg の tag ディレクトリ差し替え）すべて CAUGHT。

### 35.4 文書・表記の同期（実測で stale と確認できたもののみ）

- `native.yml` size-budget コメントの「CURRENT REALITY」数値が古かった
  （43,761,800 B = run `46445656066` 実測）。**main 現行 publish 集合（`602ad96`）を
  `git ls-tree -r -l` で実測**し **43,775,112 B**（40 MB 目安超過 1,832,072 B
  ≈ 4 %・ARM64 ペア ~6.93 MB）へ更新し、合計が再ビルド毎に数 kB 動く旨（§6）を
  明記。`native/native-bin/README.md` の同数値も出典付きで同期（超過
  ~1.82 → ~1.83 MB）。macOS fat 2 本の 6,763,312 / 6,763,536 B は main 実測と
  一致するため無変更。README ×4 の「約 41.7 MB」は 41.75 MiB に対する約数として
  なお真のため無変更（誤修正防止）。
- `tests/test_dtypes.py::test_repo_native_loader_pins_api_5` — 中身は `(6, 6)` を
  断言するのに名前が api_5 のまま（api 5→6 bump の取りこぼし。§27.5「8 本→10 本」/
  §32.4 と同種）。`..._pins_api_6` へリネーム（他参照ゼロを grep で機械確認）。
- `.github/zizmor.yml` の行スコープ ignore 4 件を再ポイント（§34 の needs 拡張
  - empty 検査と、本節の tsc leg 断言 + size-budget コメントで
    1205→1209 / 1419→1449 / 1513→1543 / 1525→1555）。
    `zizmor --offline .github`（**CI ピン 1.31.1**）= No findings（15 ignored /
    49 suppressed）で再検証し、§22 の機械比較テストも緑。refresh history に本
    pass を追記。

### 35.5 精査して「修正しない」と判断した箇所（誤修正防止の記録）

- **N20（PE スキャンの `ntpath.basename` 除去変異が生存）**: **等価変異**。
  path 修飾された `python3.dll` は現行実装では「検出 → `!= allowed` で拒否」、
  basename 無しでは「未検出 → `missing` で拒否」— **判定は同じ fail**（メッセージ
  のみ異なる）。path 修飾インポートは MSVC/maturin が生成せず、実害なし。
- **検証器 main() の dispatch 順（ELF↔MZ 入れ替え変異が生存）**: 等価変異 —
  `\x7fELF` と `MZ` は先頭バイトが排他で、順序は判定に影響しない。
- **ft wheel glob の `abi3t` トークン削除（§30.3 記録分の再確認）**: §34 の
  「ビルド専用ディレクトリ + 一致 1 本」構造の下でも等価のまま（abi3 wheel は
  常に `cp312` フロアタグで `cp315-abi3` は生成されない）。
- **`load()` の `importlib.invalidate_caches()`（削除変異が生存）**: 防御的冗長。
  FileFinder のディレクトリキャッシュは mtime で自己無効化され、`_attempted`
  ガードにより「同一プロセス内で bin_dir の内容が変わった後に再プローブする」
  現実経路が無い。ピン留めには時計操作の脆弱テストが必要で費用対効果が負 —
  **バグではない**（残る唯一の生存変異として記録する）。
- **§30.5「Verify the glibc floor」の機構記述の訂正（結論は変わらず見送り）**:
  §30.5 は「grep 不一致で pipefail により代入が失敗し `${max:-none}` 診断に
  到達しない」と書いたが、当該 step は `shell:` 未指定 = GitHub 既定の
  **`bash -e`（pipefail 無し）**で走る（§31.5 が size-budget テストについて
  公式 docs で確認したのと同じ事実）。実挙動は「GLIBC 参照ゼロでも代入は成功し
  `-> none` と表示、`${max:-GLIBC_2.0}` により**合格**」であり、これは
  「最大参照 GLIBC ≤ 2.28」の主張に対して**空真で意味的に正しい**（glibc 参照を
  持たないバイナリはフロアを満たす）。真のゲートは検証器の
  `SHT_GNU_VERNEED` 数値比較（「Verify the four linux containers」step =
  4 成果物すべてに独立配線、§30.2 の合成 ELF テストが固定済み）。修正不要。
- **Plan §3.4.6 の integration「最低限 matrix」3 セル目（3.15 GIL ×
  windows-arm64t）**: 実装は 2 セルで、§3.7 が「3.15 GIL × abi3t は
  abi3-import-windows-arm64（実 ARM64）+ ビルドジョブ dual smoke で実証済み」の
  根拠でチェック済みの**記録されたスコープ判断**。x64 系での full pytest 失敗
  連鎖の回避と CI コストの既存判断を尊重し、追加しない。
- **`official_cross.py` の skip 経路**: CI セルでは直前の install step
  （`uv pip install --system zipnn==0.5.4` / torch・safetensors）の失敗が赤、
  native core 不在は `neo_core()` の RuntimeError = exit ≠ 0 で **fail-closed**。
  exit 0 の skip は「ローカル実行時の寛容」という設計どおり。バグではない
  （35.1 の tsc leg との違いは、あちらがクラッシュ/skip を**緑で吞む**点にある）。

### 35.6 ゲート実測（統合後・すべて緑）

- `pytest tests -q` = **561 passed / 5 skipped**（採用版 `fa67c57` の収集 545 に
  本セッションの新規 **21** を加えた 566 収集 — loader 3 + recipe 2 +
  contract 11 + 検証器 5。ベースラインと統合後の収集数を worktree で機械比較し
  差分が新規 21 件ちょうどであることを確認済み）。
  **成果物なしモード**（§1.2 の両モード規程）= **425 passed / 141 skipped** で全緑。
  Phase 7 の 9 テストファイルすべて**単独実行で緑**（収集順依存なし）。
- `ruff check` / `ruff format --check`（**CI ピン 0.17.5**）・`mypy`（16 ファイル 0 件）
- `pnpm exec prettier --check .`（全ツリー）・`pnpm typecheck`・`pnpm lint`・
  `pnpm fallow:dead`・`pnpm fallow:dupes`（既存 clone group 1 件のみの exit 0）
- `zizmor --offline .github`（**CI ピン 1.31.1**）= No findings（15 ignored /
  49 suppressed）・`actionlint 1.7.7` = 既知の `windows-11-vs2026-arm`
  runner-label FP 5 件のみ・`bash -n scripts/build-native.sh` 緑
- **Rust は無変更**（git diff で確認 — §34 も Rust 無変更。cargo ゲートは対象なし）
- 変異テスト（統合後の最終ツリーで再実行）: 本セッションの修正・新規テストに
  対応する **22 変異すべて CAUGHT**（loader 6 / wheel 成員一意性 1 /
  fat スライス・遅延ロードのガード 3 / workflow 契約 8 / dual smoke 4）。
  等価変異 4（dispatch 順・ft glob 2 件・N20）と防御的冗長 1
  （invalidate_caches）のみが生存のまま = いずれも 35.5 に根拠を記録
- `render-bench.mjs --cross-check` 実走 + native.yml 抽出断言 heredoc の
  実レポートに対する exit 0 実測（35.1）

### 35.7 GitHub Actions のセッティング

**追加の設定は不要**（§25.6 / §26.6 / §27.7 / §29.3 / §30.7 / §31.7 / §32.7 /
§33.4 / §34 と同一結論）。本セッションの変更は integration 内 step の断言追加・
loader・テスト・文書のみで、ジョブ構成・トリガー・依存は不変（publish の needs
拡張は §34 側の変更）。dev push で ci.yml / native.yml / security.yml の
3 workflow が自動起動する。新規テストの追加依存は無し（contract テストは
pyyaml + 標準ライブラリのみ、recipe テストの偽ツールは既存機構）。
zizmor.yml の行番号 4 件は再ポイント済みで CI ピン 1.31.1 の 0 findings を
実測した。実走結果の確認は §1.1 の規程どおり**次ターンのユーザ指示時**。

### 35.8 残件

- dev の CI 実走確認（§33 / §34 / 本セッション分・ユーザ指示時）。本節の
  確認対象 = integration ubuntu GIL セルの tsc leg が新断言込みで緑であること
  （`tensor-tree cross-check: ran, payloads identical` の出力）・§33.1 の
  Windows ARM64 integration 2 セル復緑・§34 の publish needs 拡張後も
  main push で publish-native-bin が正常起動すること（次回 main マージ時）・
  新規テストが ubuntu / Windows ×3 / macOS の全セルで緑であること
  （symlink テストは Windows で skip される設計）。
- fresh clone での ARM64 import は引き続き実機が無いため未検証（§24.5 と同一
  条件 — CI の `abi3-import-windows-arm64` を代替根拠とする）。
- **dev の自動削除対策**（§30.8 / §30.9 / §31.8）は引き続きユーザ専任の
  設定領域。今回も push 前に `git fetch` で dev の存在と tip を確認した
  （§1.2 冒頭規程 — 本セッションは作業中に 3 コミットの外部 push を検出し、
  §23 の前例どおり統合した）。

## 36. Phase 7 追加精査 — クロスチェックの環境変数受け渡しとローダーの握手例外

> 起点は dev tip `909ddd9`。README・`Agent/` の 4 文書・配布／ネイティブ文書を
> 再読し、Phase 7 のローダー、ビルド台本、3 形式の検証器、integration /
> size-budget / publish の台本と CI 契約テストを再照合した。実測で再現できた
> 差分だけを修正し、Rust コア・出荷バイナリ・生成済み web バンドル・
> `demo-assets/` は変更していない。

### 36.1 tsc クロスチェックのレポートパスが断言側プロセスへ渡っていなかった

§35.1 は `CROSSCHECK_JSON` によって「node が書いたファイルと Python の断言が
読むファイル」を結び付けたが、ワークフロー内の代入は shell ローカル変数のまま
だった。`export` が無いため、実際のクロスチェックが成功しても、後段の
`os.environ["CROSSCHECK_JSON"]` は **KeyError** で失敗する。実ワークフローと同じ
引数で `render-bench.mjs --cross-check` を実行すると、Rust↔TS の比較自体は
`true`・`gates: PASS` である一方、子 Python の環境に同変数が無いことを再現した。

既存テストは heredoc だけを切り出し、テスト側で `CROSSCHECK_JSON` を env へ
与えていたため、この結線不良を隠していた。修正はワークフロー側の `export` 1語。
テストはステップ全体を YAML から抽出して実行する形へ強化し、偽 npm / node と
実 Python を使って次を固定した:

- 一致レポート = exit 0、skip（null）/ 不一致（false）= 非 0;
- テスト harness は `CROSSCHECK_JSON` を一切注入せず、ワークフロー自身の
  `export` だけで断言側 Python へ届くこと;
- 実レポートを使った実走でも「cross-check 成功 → 断言成功」まで通ること。

変異検証では `export` の除去が正常系を含む 3 テストを赤にすることを確認した。

### 36.2 `api_version()` の例外が `load()` の never-raises 契約を破っていた

`py/native.py` は import 例外を `reason()` へ変換していたが、origin 検査後の
`api_version()` 呼び出しは無防備だった。`mm_core` の同関数が例外を投げると、
`load()` の docstring に反して例外が呼び出し側へ脱出し、`_attempted` が既に
立つため後続呼び出しも有用な理由なしで False になる。破損した握手を再現する
テストで旧実装の `RuntimeError` 脱出を確認した。

修正は属性取得と呼び出しを既存の degrade 契約へ揃える try/except の追加だけ。
失敗は `mm_core.api_version() failed: ...` として `reason()` に残し、バージョン
不一致と同じく拒否モジュールを `sys.modules` から退避する。正常な実ネイティブ
成果物の API / ABI 判定は変更していない。新規テストは旧実装で赤、修正後に緑を
確認済み。

### 36.3 検証と Actions

- 変更前の基準: **561 passed / 5 skipped**。変更後: **562 passed / 5 skipped**。
  成果物なしモードも **426 passed / 141 skipped** で全緑。
- Ruff 0.17.5（check + format）・mypy（16 ファイル）・bash -n・ShellCheck
  0.10.0（全 severity で指摘 0）・zizmor 1.31.1（No findings; 15 ignored /
  49 suppressed）を実施。
- actionlint 1.7.7 は既知の `windows-11-vs2026-arm` runner-label 未収録 5 件のみ。
  それ以外の指摘はない（既存記録と同じ誤検出で、ワークフローは変更しない）。
- CI と同じ Node 26.10.0 / pnpm 12.8.1 で typecheck・ESLint・Stylelint・
  dependency-cruiser・Fallow dead/dupes・Prettier・Vite build・render-bench を
  実施。build による差分は `web/version.yaml` の build_time のみで、規程どおり
  復元した。Fallow の既存 note / clone group は exit 0 の現状維持。
- `main` の公開済み 10 成果物を読み取り専用の一時領域へ取り出し、現行検証器で
  全件合格を確認（Linux machine + glibc 2.28 床、macOS 両スライス、Windows
  x86_64 / ARM64 machine + flavour 別フォワーダ）。dev へ main はマージしていない。
- **追加の GitHub Actions 設定は不要**。既存の `push: [main, dev]` により CI /
  native / Security が起動する。ワークフローの行数は不変で、zizmor の行スコープ
  ignore も変わらない。実走結果の確認はユーザ指示どおり次ターンへ保留する。
