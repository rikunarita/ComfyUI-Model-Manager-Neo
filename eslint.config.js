/**
 * ESLint flat config for ComfyUI-Model-Manager-Neo.
 *
 * Layers (in order):
 *   1. ignores                — build artifacts & binaries
 *   2. typescript-eslint      — recommended TS/JS rules
 *   3. eslint-plugin-vue      — flat/recommended (via vue-eslint-parser)
 *   4. eslint-plugin-tailwindcss — Tailwind v4 class hygiene
 *   5. eslint-plugin-import-x — import hygiene & ordering (alias-aware)
 *   6. eslint-plugin-security — Node/security anti-patterns (flat/recommended;
 *                               per-rule tuning in the project overrides
 *                               layer below)
 *   7. project overrides      — parsers, globals, rule tuning
 *   8. eslint-config-prettier — MUST stay last: disables stylistic rules
 *                               that would conflict with Prettier
 *
 * Class *ordering* is delegated to prettier-plugin-tailwindcss (see the
 * `prettier` key in package.json) so the two tools never fight over the same
 * attribute.
 */
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import eslintConfigPrettier from 'eslint-config-prettier'
import importX from 'eslint-plugin-import-x'
import security from 'eslint-plugin-security'
import tailwindcss from 'eslint-plugin-tailwindcss'
import pluginVue from 'eslint-plugin-vue'
import globals from 'globals'
import tseslint from 'typescript-eslint'
import vueParser from 'vue-eslint-parser'

const dirname = path.dirname(fileURLToPath(import.meta.url))

export default tseslint.config(
  {
    name: 'mm-neo/ignores',
    ignores: [
      'web/**',
      'demo/**',
      'assets/**',
      // Installed dependencies (pnpm): formatted/linted upstream, not here.
      // (The vendored ZipNN C core this once covered is gone - the Rust
      // native core lives in native/, linted by clippy/rustfmt instead.)
      'node_modules/**',
      'dist/**',
      'coverage/**',
      // Python virtual environments (uv sync --frozen creates .venv/);
      // their site-packages ship stray .js files (torch, ...) that are not ours.
      '.venv/**',
      'venv/**',
      '**/*.tsbuildinfo',
      'pnpm-lock.yaml',
    ],
  },

  // ---- TypeScript / JavaScript ------------------------------------------------
  ...tseslint.configs.recommended,

  // ---- Vue SFCs (flat/recommended wires vue-eslint-parser internally) ---------
  ...pluginVue.configs['flat/recommended'],

  // ---- Tailwind CSS v4 ---------------------------------------------------------
  tailwindcss.configs.recommended,

  // ---- Security anti-patterns (eslint-plugin-security >= 4.0.1, flat config) ----
  // NOTE: `configs.recommended` is a SINGLE config object in this plugin
  // (not an array) — spread would crash ESLint ("object is not iterable").
  security.configs.recommended,

  // ---- Imports -----------------------------------------------------------------
  {
    name: 'mm-neo/import-x',
    files: ['**/*.{js,mjs,cjs,ts,mts,cts,tsx,vue}'],
    plugins: { 'import-x': importX },
    settings: {
      'import-x/resolver-next': [
        importX.createNodeResolver({
          extensions: ['.mjs', '.cjs', '.js', '.jsx', '.ts', '.tsx', '.vue', '.json'],
          tsconfig: { configFile: path.resolve(dirname, 'tsconfig.json') },
        }),
      ],
      // Vite/tsconfig path aliases count as internal imports
      'import-x/internal-regex': '^(src|components|hooks|scripts|types|utils)/',
    },
    rules: {
      'import-x/first': 'error',
      'import-x/newline-after-import': 'error',
      'import-x/no-duplicates': ['error', { considerQueryString: true }],
      'import-x/no-self-import': 'error',
      'import-x/no-useless-path-segments': 'error',
      'import-x/order': [
        'error',
        {
          groups: [
            'builtin',
            'external',
            'internal',
            'parent',
            'sibling',
            'index',
            'object',
            'type',
          ],
          alphabetize: { order: 'asc', caseInsensitive: true },
          'newlines-between': 'never',
        },
      ],
      'import-x/consistent-type-specifier-style': ['error', 'prefer-inline'],
    },
  },

  // ---- Parsers -------------------------------------------------------------------
  // NOTE (standards C-4, evaluated and REJECTED): `projectService` was trialled
  // here, but on memory-constrained machines (<= 2 GB) it makes ESLint load the
  // whole TS project and abort with an OOM, so the lint gate became unusable.
  // Kept on the classic parser wiring until type-aware rules are actually
  // wanted (they would need `configs.recommendedTypeChecked` anyway).
  {
    name: 'mm-neo/parser-vue',
    files: ['**/*.vue'],
    languageOptions: {
      parser: vueParser,
      parserOptions: {
        parser: tseslint.parser,
        ecmaVersion: 'latest',
        sourceType: 'module',
        extraFileExtensions: ['.vue'],
      },
    },
  },

  // ---- Project-wide options & rule tuning -----------------------------------------
  {
    name: 'mm-neo/rules',
    files: ['**/*.{js,mjs,cjs,ts,mts,cts,tsx,vue}'],
    // Re-register the plugin here: `tailwindcss.configs.recommended` scopes
    // itself to ts/tsx/js/jsx/svelte/vue, while the rules below also apply to
    // .mjs/.cjs/.mts/.cts files (e.g. .dependency-cruiser.mjs) - without this,
    // ESLint rejects the config ("could not find plugin tailwindcss").
    plugins: { tailwindcss },
    languageOptions: {
      ecmaVersion: 'latest',
      sourceType: 'module',
      globals: {
        ...globals.browser,
        ...globals.node,
      },
    },
    settings: {
      tailwindcss: {
        // Tailwind v4 entry point (theme tokens, custom utilities, layers)
        cssConfigPath: './src/style.css',
      },
    },
    rules: {
      // Vue -------------------------------------------------------------------
      // Single-word component names are the norm for dialog/response components
      'vue/multi-word-component-names': 'off',
      // Markdown descriptions are rendered intentionally
      'vue/no-v-html': 'off',
      // Both template-first (app components) and script-first (ui/ library,
      // shadcn-vue convention) SFC layouts are used deliberately
      'vue/block-order': 'off',
      // reka-ui wrapper components intentionally forward optional props
      // (class, modelValue, …) without defaults — shadcn-vue convention
      'vue/require-default-prop': 'off',

      // TypeScript --------------------------------------------------------------
      '@typescript-eslint/no-explicit-any': 'off',
      '@typescript-eslint/no-unused-vars': [
        'warn',
        {
          argsIgnorePattern: '^_',
          varsIgnorePattern: '^_',
          caughtErrors: 'none',
        },
      ],

      // Tailwind -------------------------------------------------------------------
      // Ordering is owned by prettier-plugin-tailwindcss — keep exactly one sorter
      'tailwindcss/classnames-order': 'off',
      'tailwindcss/no-custom-classname': [
        'warn',
        {
          whitelist: [
            // Design-system helpers defined in src/style.css (@layer mm-components)
            '^mm(-.+)?$',
            // Misc project-scoped classes
            '^(preview-aspect|scrollbar-none|text-shadow|text-shadow-strong|icon|dark-theme|markdown-body)$',
          ],
        },
      ],

      // Security (eslint-plugin-security — triaged 2026-10-07) ----------
      // detect-object-injection flags EVERY computed bracket access
      // (obj[dynamicKey]) — 151 hits in this codebase, all idiomatic store /
      // locale / models-by-type lookups, zero taint paths (the shipped
      // extension never evals or deserialises around them). The rule is the
      // plugin's well-known false-positive factory; disabled globally, while
      // the rest of the recommended set stays on. The two REAL signal sites
      // found on adoption (search-token RegExp construction in
      // src/utils/modelFilter.ts) are triaged inline with reasons, and the
      // dev-tool fs/path findings are scoped off below.
      'security/detect-object-injection': 'off',

      // Core ----------------------------------------------------------------------
      'no-empty': ['error', { allowEmptyCatch: true }],
    },
  },

  // ---- Dev/build tooling scope ----------------------------------------------------
  // The keystroke-to-render bench harness and the Vite config are file/path TOOLS: reading and
  // writing non-literal paths is their entire purpose (bench fixtures, JSON
  // outputs, bundle emission), and their RegExp uses compile copies of legacy
  // code for measurement. The shipped extension itself never touches node:fs.
  {
    name: 'mm-neo/rules-devtools',
    files: ['scripts/**/*.{js,mjs,cjs,ts}', 'vite.config.ts', '*.config.{js,mjs,cjs,ts}'],
    rules: {
      'security/detect-non-literal-fs-filename': 'off',
      'security/detect-non-literal-regexp': 'off',
    },
  },

  // ---- MUST be last ---------------------------------------------------------------
  eslintConfigPrettier,
)
