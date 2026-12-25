<script lang="ts">
	import { createForm, Form, Content, setFormContext, type Schema } from '@sjsf/form';
	import { setThemeContext } from '@sjsf/shadcn4-theme';
	import { components } from '#lib/components/config/formComponents.js';
	import type { UiSchemaRoot } from '@sjsf/form';
	import { untrack } from 'svelte';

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

	// The form edits the draft section; the store's autosave $effect then persists it via PUT
	// /draft. No submit button — the existing autosave owns persistence. SJSF writes a field into
	// the object its value getter returned, so the form holds its own deep $state copy and an
	// effect merges every edit back (a fresh copy per read lost them). When `keys` is given (the
	// basic/advanced split), this form owns only that disjoint subset, so two forms over one
	// section never clobber. A field the draft leaves to the backend (an absent key is its
	// default) shows the schema's scalar default, written only by an edit; object defaults stay
	// with their widgets (the threshold seeds its own).
	const cfg = projectStore.config as unknown as Record<string, Record<string, unknown> | undefined>;

	function seed(): Record<string, unknown> {
		const value: Record<string, unknown> = { ...$state.snapshot(cfg[section]) };
		for (const [k, p] of Object.entries(
			(schema.properties ?? {}) as Record<string, { default?: unknown }>
		))
			if (!(k in value) && p.default != null && typeof p.default !== 'object') value[k] = p.default;
		return keys
			? Object.fromEntries(Object.entries(value).filter(([k]) => keys.includes(k)))
			: value;
	}

	let value = $state(seed());
	let mounted = false;
	$effect(() => {
		const edited = $state.snapshot(value);
		if (!mounted) return void (mounted = true); // the first run is the visit, not an edit
		// untracked: the merge reads the section it writes
		untrack(() => {
			cfg[section] = keys ? { ...(cfg[section] ?? {}), ...edited } : edited;
		});
	});

	// svelte-ignore state_referenced_locally
	const form = createForm({
		...formTheme,
		schema,
		uiSchema,
		value: [() => value, (v) => (value = v as Record<string, unknown>)]
	});
	setFormContext(form);
</script>

<Form>
	<Content />
</Form>
