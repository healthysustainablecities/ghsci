<script lang="ts">
	import { onMount } from 'svelte';
	import { EditorView, lineNumbers } from '@codemirror/view';
	import { EditorState, Compartment } from '@codemirror/state';
	import { yaml } from '@codemirror/lang-yaml';
	import { oneDark } from '@codemirror/theme-one-dark';
	import { foldGutter, bracketMatching } from '@codemirror/language';
	import { closeBrackets } from '@codemirror/autocomplete';
	import { defaultKeymap } from '@codemirror/commands';
	import { keymap } from '@codemirror/view';

	let {
		value = $bindable<string>(''),
		readOnly = false,
		height = '500px'
	}: {
		value?: string;
		readOnly?: boolean;
		height?: string;
	} = $props();

	let editorContainer = $state<HTMLDivElement | null>(null);
	let view: EditorView | null = $state(null);
	let readOnlyCompartment: Compartment | null = null;

	// Initialize CodeMirror editor
	onMount(() => {
		if (!editorContainer) return;

		// Create compartment inside onMount to ensure it's using the correct CodeMirror instance
		readOnlyCompartment = new Compartment();

		const startState = EditorState.create({
			doc: value,
			extensions: [
				lineNumbers(),
				foldGutter(),
				bracketMatching(),
				closeBrackets(),
				keymap.of(defaultKeymap),
				yaml(),
				oneDark,
				readOnlyCompartment.of(EditorState.readOnly.of(readOnly)),
				EditorView.updateListener.of((update) => {
					if (update.docChanged) {
						const newValue = update.state.doc.toString();
						if (newValue !== value) {
							value = newValue;
						}
					}
				}),
				EditorView.theme({
					'&': {
						height: height,
						fontSize: '14px',
						fontFamily:
							'ui-monospace, SFMono-Regular, "SF Mono", Consolas, "Liberation Mono", Menlo, monospace'
					},
					'.cm-editor': {
						height: '100%'
					},
					'.cm-scroller': {
						overflow: 'auto'
					}
				})
			]
		});

		view = new EditorView({
			state: startState,
			parent: editorContainer
		});

		return () => {
			view?.destroy();
			view = null;
		};
	});

	// Sync value prop changes to editor
	$effect(() => {
		if (view && value !== view.state.doc.toString()) {
			view.dispatch({
				changes: {
					from: 0,
					to: view.state.doc.length,
					insert: value
				}
			});
		}
	});

	// Sync readOnly changes
	$effect(() => {
		if (view && readOnlyCompartment) {
			view.dispatch({
				effects: readOnlyCompartment.reconfigure(EditorState.readOnly.of(readOnly))
			});
		}
	});
</script>

<div bind:this={editorContainer} class="yaml-editor-container"></div>

<style>
	.yaml-editor-container {
		width: 100%;
		border: 1px solid var(--cds-border-subtle-01, #e0e0e0);
		border-radius: 4px;
		overflow: hidden;
		background: var(--cds-layer-01, #ffffff);
	}

	:global(.yaml-editor-container .cm-editor) {
		height: 100%;
	}

	:global(.yaml-editor-container .cm-scroller) {
		overflow: auto;
	}
</style>
