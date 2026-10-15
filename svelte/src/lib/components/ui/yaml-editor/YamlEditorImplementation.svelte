<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import { EditorView, keymap, lineNumbers } from '@codemirror/view';
	import { Compartment, EditorState, type Extension } from '@codemirror/state';
	import { defaultKeymap, history, historyKeymap, indentWithTab } from '@codemirror/commands';
	import { yaml } from '@codemirror/lang-yaml';
	import { defaultHighlightStyle, syntaxHighlighting } from '@codemirror/language';
	import { oneDark } from '@codemirror/theme-one-dark';
	import { linter, lintGutter, type Diagnostic } from '@codemirror/lint';
	import { evaluateYaml, makeValidator, type YamlResult } from './validate';
	import { themeStore } from '#lib/stores/theme.svelte.js';
	import type { Validator } from '@cfworker/json-schema';
	import * as m from '#lib/paraglide/messages.js';

	// CodeMirror implementation of the YAML editor. Parse errors show
	// inline (precise positions); the parsed value + schema diagnostics are emitted
	// via `onchange` for the host to act on (set the draft on valid, list errors).
	// The parse/validate logic lives in ./validate (pure, unit-tested).
	let {
		value = '',
		schema = undefined,
		label,
		onchange
	}: {
		value?: string;
		schema?: object;
		/** The editor's accessible name. */
		label: string;
		onchange?: (result: YamlResult & { text: string }) => void;
	} = $props();

	let container: HTMLDivElement;
	let view: EditorView | undefined;

	// The editor theme is swapped through a compartment rather than by rebuilding
	// the view, which would throw away undo history and the cursor. The light
	// branch must register `defaultHighlightStyle` explicitly: this editor has no
	// `basicSetup`, so with no theme extension CodeMirror has no highlighter at
	// all and the YAML renders monochrome.
	const themeCompartment = new Compartment();
	const editorTheme = (dark: boolean): Extension =>
		dark ? oneDark : syntaxHighlighting(defaultHighlightStyle);

	// Build the validator once per schema identity (the served schema is cached/stable).
	//
	// GUARDED because an unguarded throw here is not a local failure: Svelte runs this
	// and `onMount` below as user effects in one flush, and a throw unwinds the rest of
	// that flush. That is how ajv's CSP failure used to destroy the editor — the schema
	// blew up, `onMount` never ran, and the page rendered with no CodeMirror at all.
	// cfworker doesn't eval, so that specific cause is gone; the guard is what keeps ANY
	// bad schema a degraded editor instead of a blank one.
	let validate: Validator | null = null;
	$effect(() => {
		try {
			validate = schema ? makeValidator(schema) : null;
		} catch (e) {
			// Degrade to parse-only linting. Client validation is advisory by contract
			// (see ./validate) — the server's Pydantic model is the real gate.
			console.error('Schema validator unavailable — editing without inline validation.', e);
			validate = null;
		}
	});

	function emit(text: string): void {
		onchange?.({ ...evaluateYaml(text, validate), text });
	}

	// Inline lint: YAML parse errors only (precise positions from js-yaml's mark).
	// Schema violations are surfaced via `onchange` (the host renders the panel) —
	// mapping a JSON path back to a YAML text offset is deferred (see plan).
	const yamlParseLinter = linter((v): Diagnostic[] => {
		const text = v.state.doc.toString();
		const result = evaluateYaml(text);
		if (!result.parseError) return [];
		const len = text.length;
		const message = result.errors[0]?.message ?? m.config_invalid_yaml();
		return [{ from: 0, to: len, severity: 'error', message }];
	});

	onMount(() => {
		const extensions: Extension[] = [
			lineNumbers(),
			history(),
			keymap.of([...defaultKeymap, ...historyKeymap, indentWithTab]),
			yaml(),
			themeCompartment.of(editorTheme(untrack(() => themeStore.resolved) === 'dark')),
			lintGutter(),
			yamlParseLinter,
			EditorView.lineWrapping,
			EditorView.contentAttributes.of({ 'aria-label': untrack(() => label) }),
			EditorView.updateListener.of((u) => {
				if (u.docChanged) emit(u.state.doc.toString());
			})
		];
		view = new EditorView({
			state: EditorState.create({ doc: untrack(() => value), extensions }),
			parent: container
		});
		return () => view?.destroy();
	});

	// Follow the app theme. The read comes BEFORE the `view` guard: guarding first
	// would skip the dependency on the initial (pre-mount) run and the effect
	// would never re-run — a dead swap. Declared after `onMount` so the view
	// exists on the first flush, matching the value-sync effect below.
	$effect(() => {
		const dark = themeStore.resolved === 'dark';
		if (!view) return;
		view.dispatch({ effects: themeCompartment.reconfigure(editorTheme(dark)) });
	});

	// Push an external value change (e.g. a fresh draft load / an upload) into the
	// editor without clobbering in-progress typing: only when it actually differs.
	$effect(() => {
		const next = value;
		if (!view) return;
		untrack(() => {
			if (view && next !== view.state.doc.toString()) {
				view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: next } });
			}
		});
	});
</script>

<div
	bind:this={container}
	class="border-input overflow-hidden rounded-lg border text-sm [&_.cm-editor]:max-h-[70vh] [&_.cm-editor]:min-h-[420px]"
></div>
