import prettier from 'eslint-config-prettier';
import { fileURLToPath } from 'node:url';
import { includeIgnoreFile } from '@eslint/compat';
import js from '@eslint/js';
import svelte from 'eslint-plugin-svelte';
import { defineConfig } from 'eslint/config';
import globals from 'globals';
import ts from 'typescript-eslint';
import { loadConfig } from '@sveltejs/load-config';
import ghsci from './eslint-rules/index.js';

const svelteConfig = (await loadConfig('./', { traverse: false }))?.config;

const gitignorePath = fileURLToPath(new URL('./.gitignore', import.meta.url));

export default defineConfig(
	includeIgnoreFile(gitignorePath),
	js.configs.recommended,
	...ts.configs.recommended,
	...svelte.configs.recommended,
	prettier,
	...svelte.configs.prettier,
	{
		languageOptions: {
			globals: { ...globals.browser, ...globals.node }
		},
		rules: {
			// typescript-eslint strongly recommend that you do not use the no-undef lint rule on TypeScript projects.
			// see: https://typescript-eslint.io/troubleshooting/faqs/eslint/#i-get-errors-from-the-no-undef-rule-about-global-variables-not-being-defined-even-though-there-are-no-typescript-errors
			'no-undef': 'off',
			// A leading underscore is the near-universal "deliberately unused"
			// signal, and this codebase already writes it that way — the rule just
			// never said so, which turned an intentional marker into an error.
			// Argument position only: a parameter often has to exist to type the
			// ones after it, or to type a mock's recorded calls. An unused LOCAL has
			// no such excuse and stays an error.
			'@typescript-eslint/no-unused-vars': ['error', { argsIgnorePattern: '^_' }],
			// The app is served at the domain root (no base path — the SvelteKit BFF
			// proxies /api), and the shadcn-svelte kit passes `href` through. resolve()
			// adds friction here for no benefit, so disable the rule.
			'svelte/no-navigation-without-resolve': 'off'
		}
	},
	{
		files: ['**/*.svelte', '**/*.svelte.ts', '**/*.svelte.js'],
		languageOptions: {
			parserOptions: {
				projectService: true,
				extraFileExtensions: ['.svelte'],
				parser: ts.parser,
				svelteConfig
			}
		}
	},
	{
		files: ['src/**/*.{ts,svelte}'],
		ignores: ['src/lib/components/ui/**'],
		rules: {
			// bits-ui is the headless implementation detail of our owned shadcn-style
			// layer. Keeping the import boundary executable prevents domain components
			// from reintroducing one-off portal, focus and visual behaviour.
			'no-restricted-imports': [
				'error',
				{
					paths: [
						{
							name: 'bits-ui',
							message: 'Import the locally owned component from #lib/components/ui instead.'
						}
					]
				}
			]
		}
	},
	{
		// Every user-visible word is a message (eslint-rules/no-raw-text.js). The ui/
		// primitives carry no product copy; tests and harnesses are not shown to users.
		files: ['src/**/*.svelte'],
		ignores: [
			'src/lib/components/ui/**',
			'src/**/*.test.*',
			'src/**/*Harness*.svelte',
			'src/lib/test/**'
		],
		plugins: { ghsci },
		rules: { 'ghsci/no-raw-text': 'error' }
	},
	{
		// outline-none removes the focus ring entirely, including in forced
		// colours where it cannot be redrawn with a custom style; outline-hidden
		// is the accessible replacement (see eslint-rules/no-outline-none.js).
		// <main> outside the shell layouts risks landmark-no-duplicate-main once
		// mounted inside the layout's own <main> (see
		// eslint-rules/main-landmark-in-shell-only.js).
		// px font sizes don't follow the user's text-size setting; rem sizes do
		// (see eslint-rules/no-px-font-size.js). Every <th> needs scope and every
		// <table> a name (see eslint-rules/table-semantics.js).
		files: ['src/**/*.{svelte,ts}'],
		ignores: ['src/**/*.test.*', 'src/lib/test/**'],
		plugins: { ghsci },
		rules: {
			'ghsci/no-outline-none': 'error',
			'ghsci/main-landmark-in-shell-only': 'error',
			'ghsci/no-px-font-size': 'error',
			'ghsci/table-semantics': 'error'
		}
	}
);
