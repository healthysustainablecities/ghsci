<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import { EditorView, keymap, lineNumbers } from '@codemirror/view';
	import { EditorState, type Extension } from '@codemirror/state';
	import { defaultKeymap, history, historyKeymap, indentWithTab } from '@codemirror/commands';
	import { yaml } from '@codemirror/lang-yaml';
	import { oneDark } from '@codemirror/theme-one-dark';
	import { linter, lintGutter, type Diagnostic } from '@codemirror/lint';
	import { evaluateYaml, makeValidator, type YamlResult } from './validate';
	import type { Validator } from '@cfworker/json-schema';

	// Reusable CodeMirror 6 YAML editor with schema validation. Parse errors show
	// inline (precise positions); the parsed value + schema diagnostics are emitted
	// via `onchange` for the host to act on (set the draft on valid, list errors).
	// The parse/validate logic lives in ./validate (pure, unit-tested).
	let {
		value = '',
		schema = undefined,
		readonly = false,
		onchange
	}: {
		value?: string;
		schema?: object;
		readonly?: boolean;
		onchange?: (result: YamlResult & { text: string }) => void;
	} = $props();

	let container: HTMLDivElement;
	let view: EditorView | undefined;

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
		const message = result.errors[0]?.message ?? 'Invalid YAML';
		return [{ from: 0, to: len, severity: 'error', message }];
	});

	onMount(() => {
		const extensions: Extension[] = [
			lineNumbers(),
			history(),
			keymap.of([...defaultKeymap, ...historyKeymap, indentWithTab]),
			yaml(),
			oneDark,
			lintGutter(),
			yamlParseLinter,
			EditorView.lineWrapping,
			EditorView.editable.of(!readonly),
			EditorState.readOnly.of(readonly),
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
