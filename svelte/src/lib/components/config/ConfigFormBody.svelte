<script lang="ts">
	import { createForm, Form, Content, setFormContext, type Schema } from '@sjsf/form';
	import { setThemeContext } from '@sjsf/shadcn4-theme';
	import * as components from '@sjsf/shadcn4-theme/new-york';
	import type { UiSchemaRoot } from '@sjsf/form';

	import * as formTheme from './formTheme';
	import { projectStore } from '#lib/stores/project.svelte.js';

	let {
		section,
		schema,
		uiSchema = {},
		keys
	}: { section: string; schema: Schema; uiSchema?: UiSchemaRoot; keys?: string[] } = $props();

	// Generated fields render through the app's OWN shadcn (new-york) components, so they are
	// visually identical to the hand-built editors.
	setThemeContext({ components });

	// Two-way bind the form value into the draft section. SJSF writes edits back through `set`,
	// mutating projectStore.config[section]; the store's autosave $effect then persists via PUT
	// /draft. No submit button, no manual onChange — the existing autosave owns persistence.
	// When `keys` is given (the basic/advanced split), this form owns only that disjoint subset:
	// it reads just those keys and merges them back, so two forms over one section never clobber.
	const cfg = projectStore.config as unknown as Record<string, Record<string, unknown> | undefined>;

	function readValue(): unknown {
		const obj = cfg[section];
		if (!keys || !obj) return obj;
		const picked: Record<string, unknown> = {};
		for (const k of keys) if (k in obj) picked[k] = obj[k];
		return picked;
	}
	function writeValue(v: unknown): void {
		if (!keys) cfg[section] = v as Record<string, unknown>;
		else cfg[section] = { ...(cfg[section] ?? {}), ...(v as Record<string, unknown>) };
	}

	// svelte-ignore state_referenced_locally
	const form = createForm({ ...formTheme, schema, uiSchema, value: [readValue, writeValue] });
	setFormContext(form);
</script>

<Form>
	<Content />
</Form>
