# 開発メモ — ComfyUI-Model-Manager-Neo

本ファイルは、設計判断・開発規程・今回の変更を整理した保守用の記録です。
計測の一次資料は [`../docs/BENCH.md`](../docs/BENCH.md)、環境の一次資料は
[environment-report.md](environment-report.md) と
[environment-report-2.md](environment-report-2.md) にあります。
過去の詳細な開発経過は git 履歴に保持しています。

## 1. 恒久規程

- 実装は `dev` ブランチで行い、`main` への反映とリリースはユーザーが行う。
- 推測で実装しない。外部 API の仕様は公式文書・上流ソースで確認する。
- 生成物（`web/`、`tsconfig.tsbuildinfo` など）は手編集せず、元ソースから再生成する。
- コミット前にフロントエンドの型検査・lint・ビルドと、Python の lint・テストを実行する。
- Rust は `check` を常用し、`test` は必要な範囲に絞る。`clippy` と `rustfmt` を品質ゲートにし、
  `build` は最終確認で行う。
- 回帰テストは、修正対象の接合部まで検証する。可能なら変更を意図的に壊して失敗することも確認する。
- ユーザー向け README / USAGE は 4 言語を同期する。
- セキュリティ設定の例外には理由を記録する。理由のない抑止を追加しない。
- `assets/demo/` はユーザー管理領域として、今回の依頼に限って配置を移動した。

## 2. アーキテクチャの要点

- バックエンドは ComfyUI プロセス内の `aiohttp` ルート。モデル一覧・ハッシュ・ヘッダ解析・
  ウォッチャー・ZipNN はプリビルド Rust コアで高速化し、利用可能でない場合は Python に退避する。
- ダウンロードはバックエンドの永続タスクとして動作し、WebSocket で進捗を通知する。
- Hugging Face / ModelScope / CivitAI のモデルカードは notes の YAML front-matter と
  Markdown 本文に保存する。ハブ README は HTML allowlist でサニタイズしてから保存する。
- モデル詳細は必要になった時点で読み込み、ライブラリ全体を走査しない。
- UI は Vue 3・Tailwind CSS v4・reka-ui。Liquid Glass は極薄のリム、重なるハイライト、
  半透明の表面で構成し、ダーク／ライトの両方でコントラストを確保する。

## 3. 今回の変更

### 3.1 モデルカードの説明

Hugging Face / ModelScope の README 取得・サニタイズ・front-matter マージは既に実装済みでした。
`tests/test_hub_readme.py` のローカルモック検証で回帰がないことを確認し、既存修正を保持しました。

### 3.2 バージョン確認・再ダウンロード

- モデル詳細の上部バーに、更新アイコンとダウンロードアイコンを重ねたボタンを追加した。
- 「最新バージョンを再ダウンロード」はハブの既定リビジョンを再解決する。
- 「バージョンを確認・新規ダウンロード」は HF / ModelScope では 40 桁の 16 進数コミットを
  必須にし、CivitAI ではバージョン名一覧から選択できる。
- 既存の保存先（種別・ディレクトリ・ファイル名）を維持し、共通のダウンロードタスクを使う。
- 新ファイルの取得成功后、旧モデル・プレビュー・説明をバックアップへ移動し、
  アトミックに置換する。失敗時は旧ファイル一式を復旧する。
- タスク作成後に既存ファイルが変更された場合は上書きを拒否する。
- Hugging Face はタスクの `revision` を URL 内のリビジョンより優先する。
- ModelScope は `?revision=` と `/files/<path>` を解決し、SDK の `revision` 引数に渡す。

### 3.3 Liquid Glass

- ガラス表面のぼかし・彩度を調整し、上面と下面の極薄ハイライトを追加した。
- ボタンは押し込みと浮き上がりの軌道を統一し、カードとタスク行は控えめな光の移動に変更した。
- `prefers-reduced-motion` の対象をテレポートされたダイアログにも拡張した。
- ComfyUI の非レイヤー `button` / `input` / `[role=dialog]` スタイルが拡張の
  レイヤー CSS を上書きし、Windows 風の不透明なボタンに退化する問題を修正した。
  光学素材だけをスコープ付き非レイヤー CSS で保護し、色調はカスタムプロパティで
  切り替える構成にした。ボタン・入力・タブ・ツリー行・カード・タスク・進捗・
  ダイアログ・ツールチップに同じ素材を適用した。

### 3.4 整理

- デモ素材を `demo-assets/` から `assets/demo/` へ移動し、全参照を更新した。
- プリビルトバイナリの配置を `native/bin/` に統一した。
- UI パフォーマンスマークは既に撤去済みであり、設定・スクリプトが残っていないことを確認した。
- 内部計画番号・内部段階名をコード、Actions、文書から除去した。

## 4. 検証

- フロントエンド: `vue-tsc`、ESLint、Stylelint、Prettier、Vite build。
- Python: Ruff、mypy、pytest。再ダウンロードの置換・復旧・競合検知・HF/ModelScope README のテストを追加。
- 詳細な結果と環境変数の調査は [verification.md](verification.md) に記録する。

## 5. 既知の制約

- 既存ファイルの競合検知はサイズと mtime を用いる。同一タイムスタンプ・同一サイズの
  同時書き込みを完全に判別するにはハッシュ化が必要だが、大容量モデルの作成時ハッシュ化は
  コストが大きいため採用していない。
- Hugging Face ミラー選択時は Xet をプロセス全体で無効化する。これは既存の明示的な設計であり、
  公式エンドポイントへ戻すには ComfyUI の再起動が必要。

## 6. OSV-Scanner トリアージ記録

`osv-scanner.toml` / `native/osv-scanner.toml` の例外項目の恒久記録（各ファイルヘッダ参照）。

### 2026-12-06 — vue-i18n GHSA-mp7h-j8pr-w35w（OSV データ偽陽性・有効期限 2027-03-06）

- **経緯**: Dependabot PR #143〜#145（vue-i18n 11.4.22 / filelock 4.3.0 / minimatch 11.0.10）の
  マージ後、Security ワークフローの `osv-full` ジョブが main への push 3件連続で失敗。
- **原因**: GHSA-mp7h-j8pr-w35w（High, CVSS 7.3, CWE-1321: `mergeLocaleMessage()` 等の `locale`
  引数経由のプロトタイプポイズニング、2026-12-04 公表）が pnpm-lock.yaml の vue-i18n 11.4.22
  に検出された。
- **調査結果**（2026-12-06 に一次資料で照合）:
  - GitHub 公式 advisory データ（advisories API）では vue-i18n の対象範囲は
    `>=7.0.0, <9.0.0`（パッチなし・EOL ライン）/ `>=9.0.0, <=11.4.13`（修正: **11.4.14**）/
    `>=12.0.0-alpha.1, <=12.0.0-alpha.4`（修正: 12.0.0-alpha.5）。**11.4.22 は対象外**。
  - 一方 OSV レコードでは第1レンジの `<9.0.0` 上限が GHSA→OSV 変換で失われ
    `{introduced: 7.0.0}` の開放区間化残留のため、osv-scanner v2.7.1 は **>=7.0.0 の全バージョン**
    をマッチさせる（OSV query API で 11.4.22 と npm 最新 11.4.25 の両方がヒットすることを確認）。
    提案される「修正版」は 12.0.0-alpha.5（プレリリース）で、採用すべきでない。
  - Dependabot は本 advisory のアラートを上げていない（GitHub 公式データを用いるため）。
  - アプリコードは脆弱な `merge*` API を一切呼ばない。`src/i18n.ts` は `setLocaleMessage` のみを使用し、
    locale は `normalizeLocale()` が固定集合 {'en','zh','zh-TW','ja'} に丸める。実露出ゼロ。
  - チェックサム検証した osv-scanner v2.7.1（CI と同一版）で修正前の検出を再現のうえ、
    `[[IgnoredVulns]]` 追加後の exit 0 をローカルで確認。
- **対応**: ルート `osv-scanner.toml` に `[[IgnoredVulns]]`（id スコープ＝利用可能な最小範囲。
  vue-i18n の別の新 advisory は従来どおり失敗する）と `effectiveUntil = 2027-03-06` を追加。
- **再レビューの契機**: OSV 側がレンジを修正した場合（または vue-i18n 12 が stable 化した場合）は
  エントリを削除。有効期限到達時は再スキャンして確認すること。
- **併記メモ**: `web/manager.js`（コミット済みビルド成果物）は vue-i18n **11.4.20** 時代のバンドルで、
  ロックファイルの 11.4.22 化より古い。osv-scanner はロックファイルのみスキャンするため CI には
  影響しないが、脆弱性修正（GHSA-786j-gfwp-vhm5 含む）を実際にユーザーへ届けるには
  `pnpm build` による再ビルド＆コミットが必要 → **この是正を自動化したのが §7 の web-bundle
  ワークフロー（同日追加）**。

## 7. コミット済み web/ バンドルの鮮度自動化（web-bundle ワークフロー）

### 2026-12-06 — `.github/workflows/web-bundle.yml` 新設 + publish-bin の rebase-safe push 化

- **課題**: `web/` はコミット済みビルド成果物（vite の outDir、ComfyUI が直接配信）だが、
  ソース/ロックファイルとの鮮度を保証する機構がなかった。Dependabot PR #143（vue-i18n
  11.4.20→11.4.22）でロックファイルだけが進み、`web/manager.js` は旧バンドルのまま残った
  （§6 併記メモ）。`tests/test_distribution.py` の version-triple テストは
  pyproject/package.json/version.yaml の整合しか見ず、バンドル本体のドリフトは検出できない。
- **機構**（native.yml の publish-bin ジョブの先例に従う）:
  - トリガー: `main` への push かつ frontend ビルド入力に接触した場合のみ
    （paths: `src/**`, `assets/**`（`?raw` import を含む）, `index.html`, `vite.config.ts`,
    `postcss.config.js`, `tsconfig.json`, `package.json`, `pnpm-lock.yaml`,
    `pnpm-workspace.yaml` — vite.config.ts と照合して確定）。`web/` 自体は trigger path に
    含めず自己トリガーによるループを防止（token コミットは workflow を起動しない二重の保険）。
    `workflow_dispatch` で手動再ビルドも可。
  - ツールチェーンは CI と完全一致: pnpm は `packageManager` 経由（action-setup に `version:`
    を渡さない — ci.yml ヘッダの ERR_PNPM_BAD_PM_VERSION 注記）、node 26.10.0、
    `pnpm install --frozen-lockfile` → `pnpm typecheck`（書き戻しゲート）→
    `pnpm exec vite build`（ci.yml の `pnpm build` を使わない慣習と同じ）。
  - `git add -A web`（削除もステージ: vite は outDir を空にするため旧ハッシュ chunk が消える）で
    diff が空なら no-op、あれば github-actions[bot] として
    `chore(web): rebuild the committed bundle from <sha7>` でコミット。
  - メインのみ書き込み（`if: github.ref == 'refs/heads/main'`）、トップレベル `permissions: {}` +
    ジョブレベル `contents: write`（publish-bin 形）。concurrency は `web-bundle-<ref>` /
    `cancel-in-progress: false`（キューイング。push 途中のキャンセルを避ける）。
- **main へのセカンドライターと競合安全**: 本ワークフロー（web/）と publish-bin（native/bin/）が
  ともに main へ push するようになったため、publish-bin の素の `git push` を
  **rebase-safe push（`git fetch --depth=1 origin main` + `git rebase FETCH_HEAD` +
  リトライ×3、成功で exit 0 / 失敗は loud に exit 1）**に置換。web-bundle.yml も同一スニペット。
  書き込みパスが排他（web/ vs native/bin/）のため rebase の内容競合は構造的に発生しない。
  契約テスト（test_native_workflow_contract.py）は publish-bin の `if`/`needs`/download-artifact
  しか固定しておらず、コミットステップ本文は非固定 → 変更は安全。zizmor の行番号 ignore は
  全て ≤1555 行で編集位置（~1866 行）より前 → 影響なし（機械的テストも再確認済み）。
- **why verify-only ではないか**: リポジトリのコミット済みアーティファクト方針は「bot が
  再ビルドしてコミット」（publish-bin 先例）。鮮度管理は配管でありリリースではない
  （タグ/Release/レジストリは §1 どおりユーザー担当）。verify-only にすると frontend に
  影響する全 PR（Dependabot 含む）が再ビルド済みバンドルを積まなければならなくなり、
  同じ保証により多くの moving parts が増える。
- **検証**（すべてローカル、2026-12-06）: YAML parse OK / 全 run ステップ `bash -n` OK /
  CI ピン zizmor 1.31.1 `--offline` → **0 findings**（checkout の inline
  `# zizmor: ignore[artipacked]` は publish-bin 形式＋理由明記）/
  `pytest tests/test_native_workflow_contract.py tests/test_distribution.py` → **65 passed**。
  マージ後は workflow_dispatch でエンドツーエンド検証（初回 bot コミットが web/ を
  11.4.22 バンドルへ更新）。
- **再レビューの契機**: vite ビルド構成（outDir/entry/alias/define）や pnpm ツールチェーンの
  変更時は paths filter とピン（node/pnpm action SHA）の再監査。paths に新しいビルド入力を
  追加する場合は必ず vite.config.ts / pnpm-workspace.yaml と照合すること。

### 2026-12-06（続）— 競合リカバリ修正: rebase → reset＋成果物再生成（native run #500 事故）

- **事故**: native #500（efdc716）の publish-bin で `git push` が rejection された。web-bundle
  dispatch の bot コミット（64a160a）が先に着地したため（競合は設計どおり検知 ✓）。しかし
  当初の修正だった `git fetch --depth=1` + `git rebase FETCH_HEAD` は、**shallow クローン
  （fetch-depth: 1）では merge-base を計算できない**ため grafted root から履歴全量を再生
  （"Rebasing (1/2)"）し、web/manager.js・web/version.yaml の架空 add/add 競合で失敗した。
- **修正**（両ファイル共通）: **履歴をたどらない。** push rejection 時: `git fetch origin main`
  → `git reset --hard FETCH_HEAD` → 成果物を再適用 → 再コミット → push（リトライ×3、
  失敗は loud に exit 1）。
  - publish-bin: コミット前に native/bin を $RUNNER_TEMP へバックアップ（40MB のコピーなら
    instant、Rust 再ビルドは 20 分を要する）。reset 後に copy-back + `git add -f` + 再コミット。
  - web-bundle: reset 後 `pnpm exec vite build`（warm なら数秒）で新 tip のソースから
    再生成 + `git add -A web` + 再コミット。メッセージの sha は `git rev-parse --short=7 HEAD`
    （＝バンドルが実際にビルドされたソースを名指しする）。
  - 再適用後に diff が空（新 tip に同一成果物が既にある）→ exit 0（目的達成）。
  - 書き込みパスが排他（native/bin vs web/）のため、reset が他ライターの内容を壊すことは
    ない。
- **検証**: ローカル二人ライター・シミュレーション（simtest）で両フェーズを確認。
  **フェーズ1（旧スニペット）は #500 の失敗をverbatim再現**（forced update →
  Rebasing (1/2) → add/add 競合 → rc=1）、**フェーズ2（新スニペット）は成功**
  （線形履歴 seed→web→bin、両ライターの内容とも無傷）。加えて YAML parse、`bash -n`、
  prettier 3.10.1 `--check`（両ファイル unchanged）、zizmor `--offline` 0 findings、
  pytest 契約+distribution 65 passed。
- **教訓**: shallow クローンでのリカバリに rebase/pull を使ってはならない（merge-base が
  計算できない）。reset＋成果物再生成を使うこと。リカバリ経路はマージ前に競合シミュレー
  ションで検証する——今回は本番（#500）で判明したため、今後は必ず事前検証する。
- native #501（9d14afe）は初回 push で成功（そのウィンドウでは競合なし）。main の
  native/bin は 8d91dcf6 時点で最新。

## 8. main 側 serde_json 修正（2026-12-12）— RUSTSEC-2026-0649/0650（+0659）

- **経緯**: main@c38acc9 に対する定期 Security run（#278、2026-12-07 12:25 UTC）が osv-full
  で失敗。native/Cargo.lock の serde_json 1.0.154 が RUSTSEC-2026-0649（RawValue の
  Map からのデシリアライズが JSON validation をスキップ、introduced 1.0.131）と
  RUSTSEC-2026-0650（untrusted input の Value パースでスタックオーバーフローの可能性、
  introduced 1.0.29）に検出され、**両方とも 1.0.157 で修正**。code scanning アラート
  #188/#189 が main で open のまま残った。その後 OSV に第3の advisory
  RUSTSEC-2026-0659（1.0.156 で修正）が追加されたが、1.0.157 は3件すべてをカバーする。
- **対応**: dev 側の修正コミット **8d7aba6c**（2026-12-08、作者 rikunarita）の
  **Cargo.lock ハンクのみ**を main へ適用（+2/-2: version と checksum）。同コミットの
  MEMO/verification ハンクは dev セッション固有の記録のため不採用。checksum は
  crates.io sparse index で独立検証（1.0.157 = debc07d7…eb9cc、yanked ではない）。
- **検証**: osv-scanner v2.7.1（CI 同版）で二段構え — 修正前 lock は検出を再現
  （exit 1、上記 RUSTSEC 3件）、修正後 lock は **No issues found（exit 0）**。
- **なぜ push イベントが必須か**: プリビルドバイナリ（native/bin）はコンパイル済み
  成果物であり、lock 更新だけではバイナリ内の脆弱コードは消えない。main への push
  後の publish-bin 再ビルド&コミットで初めて配布バイナリからも除去される
  （＝API コミットだけでは完結しない）。
- **見通し**: Security（osv-full）が緑になればアラート #188/#189 は fixed として
  auto-close。native のフルマトリクスは 1.0.157 でコンパイルされる。CI は
  Python のみゲートで影響なし。
- **注記**: 将来 dev を main へマージする際、8d7aba6c と本コミットは同一変更のため
  マージはクリーンに解決される。
