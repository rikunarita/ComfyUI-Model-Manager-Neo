# `bin/` — 配布用プリビルド ネイティブコア（唯一の供給経路）

`py/native.py` が **sys.path に追加して import するだけ** のプリビルド
`mm_core` 拡張モジュールを置くディレクトリです（コンパイル不要・pip 不要・
ネットワーク不要）。旧 `third_party/`（vendored C コア）の撤去により、
ここが**唯一のネイティブコア供給経路**になりました: ZipNN の
圧縮/解凍/デルタ/バッチ、スキャン、ヘッダ解析、ハッシュ、プレビュー WebP
codec はすべてこのコアが実行します（ロード失敗時の挙動は機能ごと —
ZipNN 系は明確なエラー、読み取り系は Python フォールバックへデグレード）。

## レイアウトと命名

```
bin/
├─ linux-x86_64/mm_core.abi3.so        # glibc >= 2.28（Debian 10 / Ubuntu 20.04+）
├─ linux-aarch64/mm_core.abi3.so       # glibc >= 2.28
├─ macos-universal2/mm_core.abi3.so    # x86_64 + arm64（lipo 済み fat binary）
├─ windows-x86_64/mm_core.pyd          # MSVC ビルド
├─ windows-arm64/mm_core.pyd           # MSVC ビルド（ARM64 Windows ホスト）
├─ linux-x86_64t/mm_core.abi3t.so      # フリースレッド CPython 3.15+（glibc >= 2.28）
├─ linux-aarch64t/mm_core.abi3t.so     # 同上
├─ macos-universal2t/mm_core.abi3t.so  # 同上（fat binary）
├─ windows-x86_64t/mm_core.pyd         # 同上（MSVC ビルド）
└─ windows-arm64t/mm_core.pyd          # 同上（MSVC ビルド・ARM64 Windows ホスト）
```

- **GIL 成果物（abi3・CPython Stable ABI、フロア `abi3-py312`）**: 5 プラット
  フォーマ × 1 バイナリが CPython **3.12 以降**の全バージョンで動作します
  （旧 C コアの版別 .so ×6 が不要）。
- **フリースレッド成果物（abi3t・PEP 803、フロア `abi3t-py315`）**: `<tag>t/`
  ディレクトリの 5 本。CPython **3.15 以降**のフリースレッド build と GIL
  build の**両方**がロードできます（逆にフリースレッド build は通常の abi3
  成果物をロードできないため、`py/native.py` のローダーが解釈系 flavour を
  検出し `<tag>t` だけを渡します）。
- CI が import を実証します: `abi3-import`（ubuntu）が linux 成果物を
  4 セルで（abi3 = CPython 3.12/3.14、abi3t = 3.15 の GIL/フリースレッド両方）、
  `abi3-import-windows-arm64`（windows-11-vs2026-arm）が windows-arm64
  成果物を同じ 4 セルで検証します。
- Linux/macOS の `.abi3.so` / `.abi3t.so` は CPython の `EXTENSION_SUFFIXES`
  に含まれる正式サフィックスです。**Windows だけは `mm_core.pyd`**
  （`.abi3.pyd` / `.abi3t.pyd` ではない）: Windows CPython の
  `EXTENSION_SUFFIXES` は `.pyd` 系のみで、ABI タグ付きファイル名は存在
  しません（元設計の表記を実態に合わせて調整。flavour の分離は
  ディレクトリ名 `<tag>` / `<tag>t` だけが担います）。
- **Windows のタグは「CPU」ではなく「プロセス（解釈系）のアーキテクチャ」で選ばれます**:
  CPython の `platform.machine()` は WMI 経由で **CPU のネイティブ**
  アーキテクチャを返すため（`Lib/platform.py` の
  `_get_machine_win32()` — 「WOW64 プロセスはネイティブアーキテクチャを
  隠す」、3.12〜3.15 で不変）、ARM64 Windows 上の **x64 エミュレート
  解釈系**は `ARM64` を報告します。この構成（Windows on ARM で CUDA 版
  PyTorch を使う場合の構成 — Arm ネイティブ wheel は CPU 専用）では
  `windows-x86_64/` の成果物が正しく、ARM64 の `.pyd` は x64 プロセスに
  ロードできません。
  `py/native.py` は `PROCESSOR_ARCHITECTURE`（無ければ
  `sysconfig.get_platform()` の `win-amd64` / `win-arm64`）でプロセス側の
  アーキテクチャを判定し、ネイティブ ARM64 解釈系だけが
  `windows-arm64/` を使います。x86（32bit）・ARM64EC 等は成果物が無いため
  fail-closed で「未対応 + 理由」を返します。
- サイズ予算: **1 バイナリ ≤ 5 MB = ハード上限**（macOS universal2 は
  per‑arch スライス判定・fat ファイルは ≤ 10 MB）、**10 本合計 ≤ 40 MB =
  目安**（超過は warning のみで run はブロックしない）。現行の出荷構成は
  **43,777,608 B（41.75 MiB）で目安を 1,834,568 B（1.75 MiB・約 4.37 %）
  超過**しています（main tip `7b68fb2` の 10 成果物を
  `git ls-tree -r -l -- native/bin` で実測。合計は再ビルド毎に数 kB 動きます —
  commit 刻印が core_version に埋め込まれるため、直近の実測値は
  602ad96 = 43,775,112 B / run 46445656066 = 43,761,800 B /
  `c38acc9` = 43,766,408 B / `848851a` = 43,770,408 B と異なります
  （Agent/MEMO.md）。内訳は native.yml
  `size-budget` の job summary。最大の要因は macOS universal2 fat 2 本 =
  各 6,763,312 / 6,763,536 B（これは 602ad96 時から不変）。ハード上限は全て緑）。
  CI の `size-budget` ジョブが毎 run でゲートし、10 本すべての存在
  （5 abi3 + 5 abi3t の形状契約）も検査します（FAT_MAGIC を content 判定
  するためディレクトリ断片が失われても堅牢）。
- `.gitignore` は `*.so` を無視したままです（**dev/PR ワークツリーでローカルの
  debug ビルドを誤コミットしないため**）。main では `publish-bin` ジョブが
  release 成果物を `git add -f` で強制追加します — 一度追跡されれば clone に
  含まれるため、「新規 clone がコンパイラ・pip・ネットワークなしで動作する」要件は
  gitignore と両立します。

## バイナリの生成と更新（CI）

`native.yml` の `publish-bin` ジョブが **main への push 時のみ**、
4 ビルドジョブ（linux = zigbuild glibc 2.28 床 / macOS = maturin universal2 +
lipo / windows = MSVC x86_64 / windows-arm64 = MSVC ARM64（windows-11-vs2026-arm）。
各ジョブが GIL/フリースレッド両 flavour を生成）の成果物 10 本を、
同じ run の `size-budget`、`integration`、両 ABI import 行列が成功した後に
このディレクトリへステージし、差分があるときだけコミット＆プッシュします
（GITHUB_TOKEN・contents: write。トークン由来のコミットは Actions を
再トリガーしないためループしません）。ステージングは
**ディレクトリタグ優先**（upload は `<tag>/` 構造を保持）、content 分類
（ELF e_machine / Mach-O FAT magic / `.abi3t.so` 名）はフォールバックで、
フォールバックは**素の `.pyd` を意図的に拒否**します — Windows の 4 成果物
（x86_64/arm64 × GIL/t）は同じファイル名（`mm_core.pyd`）なので、
ディレクトリタグだけが両者を区別できるためです（誤ステージは abi3 バイナリを
フリースレッドユーザーへ配ってしまう）。dev / PR の run は**検証のみ**で
publish しません — dev ワークツリーの `.so` はローカルビルド用（下記）で
gitignore のまま、リリースタグは main が既に持つバイナリをそのまま出荷します。

## 手動再生成（開発用）

各 OS のホストで（詳細は [`../README.md`](../README.md)）:

```bash
scripts/build-native.sh --target linux-x86_64 --size-gate     # 任意の Linux ホスト
scripts/build-native.sh --target linux-aarch64 --size-gate    # 任意の Linux ホスト（zigbuild クロス）
scripts/build-native.sh --target macos-universal2 --size-gate # macOS ホスト
scripts/build-native.sh --target windows-x86_64 --size-gate   # Windows x86_64 ホスト
scripts/build-native.sh --target windows-arm64 --size-gate    # ARM64 Windows ホスト（aarch64-pc-windows-msvc 必須）

# abi3t（<tag>t）は Python >= 3.15 のホスト解釈系が追加条件（PyO3 host >=
# target 制約。GIL build で可）:
scripts/build-native.sh --target linux-x86_64t --size-gate
scripts/build-native.sh --target linux-aarch64t --size-gate
scripts/build-native.sh --target macos-universal2t --size-gate # macOS ホスト
scripts/build-native.sh --target windows-x86_64t --size-gate   # Windows x86_64 ホスト
scripts/build-native.sh --target windows-arm64t --size-gate    # ARM64 Windows ホスト
```

開発ループでは debug ビルドで十分です（api_version ハンドシェーク・全 pytest・
bench cross-check が release と同一結果）:

```bash
cd native && CARGO_BUILD_JOBS=1 cargo build -p mm-core
cp target/debug/libmm_core.so bin/linux-x86_64/mm_core.abi3.so
```
