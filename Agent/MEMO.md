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
  `pnpm build` による再ビルド＆コミットが必要（リリースはユーザー担当規程のため今回は見送り、
  報告のみ）。
