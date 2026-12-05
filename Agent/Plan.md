# 開発ガイド

| 項目         | 内容                                          |
| ------------ | --------------------------------------------- |
| 対象ブランチ | `dev`                                         |
| 目的         | 実装・検証・文書更新を再現可能な手順で進める  |
| 一次根拠     | 実コード、テスト結果、CI ログ、上流の公式仕様 |

内部の計画固有番号や作業段階の識別子は文書・コードに残さない。

## 1. 実装手順

1. `dev` の最新状態を確認し、作業ツリーをクリーンにする。
2. 対象機能の既存実装とテストを読み、修正済みでないか確認する。
3. 小さな単位で実装し、型検査・lint・関連テストを実行する。
4. 回帰テストを追加し、可能なら修正を意図的に壊して捕捉力を確認する。
5. 4 言語の README / USAGE、`Agent/MEMO.md`、必要に応じて本ガイドを更新する。
6. 本番バンドルを再生成し、ビルド成果物とローカル参照を確認する。
7. `dev` にコミット＆プッシュし、GitHub Actions の結果を確認する。

## 2. コマンド

### フロントエンド

```bash
pnpm install --frozen-lockfile
pnpm typecheck
pnpm lint
pnpm lint:css
pnpm format:check
pnpm deps
pnpm fallow:dead
pnpm fallow:dupes
pnpm exec vite build
```

### Python

```bash
python -m pytest tests -q
ruff check py __init__.py tests scripts conftest.py
ruff format --check py __init__.py tests scripts conftest.py
python -m mypy
```

### Rust

```bash
cd native
cargo fmt --all -- --check
cargo check --workspace
cargo clippy --workspace --all-targets --all-features -- -D warnings
cargo test -p znn-codec
cargo build --release -p mm-core
```

## 3. 文書マップ

- `README*.md`: 導入、機能、元リポジトリからの変更点。
- `docs/USAGE*.md`: 利用手順。
- `docs/BENCH.md`: 性能計測。
- `native/README.md`: Rust ワークスペースと配布物。
- `Agent/MEMO.md`: 設計判断と変更記録。
- `Agent/verification.md`: 検証結果と調査回答。

## 4. 品質基準

- 型エラー、lint エラー、テスト失敗を残したまま完了にしない。
- 新しい HTTP パラメータはサーバー側でも検証する。
- ダウンロードの置換は、検証後にだけ既存ファイルへ影響させる。
- 例外設定・セキュリティ上の抑制には理由を記録する。
- バイナリは `native/bin/`、デモ素材は `assets/demo/` に配置する。
