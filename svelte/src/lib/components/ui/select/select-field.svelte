<script lang="ts" generics="T extends string = string">
	import type { ComponentProps, Snippet } from 'svelte';
	import { Label } from '#lib/components/ui/label/index.js';
	import Select from './select.svelte';

	// Label + Select + the small grey note underneath: the shape every settings
	// dropdown was hand-assembling, `for`/`id` pair included. The id is generated
	// unless one is passed, so a dropdown rendered inside an {#each} cannot
	// collide with its siblings — which is the bug the hand-built `dst-${id}`
	// naming existed to dodge.
	//
	// Spacing is fixed at `space-y-2`. A layout that needs something else keeps
	// assembling Label + Select itself; one wrapper is not worth two `class`
	// props that shadow each other.
	let {
		label,
		labelClass,
		description,
		id,
		value = $bindable(),
		...selectProps
	}: {
		label: string;
		/** Section headings style their labels; the rest take the default. */
		labelClass?: string;
		/** Plain text, or a snippet when the note needs markup. */
		description?: Snippet | string;
		id?: string;
	} & Omit<ComponentProps<typeof Select<T>>, 'id'> = $props();

	// `$props.id()` may only initialise a top-level `const`, so the fallback is a
	// separate step rather than a destructuring default.
	const generatedId = $props.id();
	const fieldId = $derived(id ?? generatedId);
</script>

<div class="space-y-2">
	<Label for={fieldId} class={labelClass}>{label}</Label>
	<Select id={fieldId} bind:value {...selectProps} />
	{#if description}
		<p class="text-muted-foreground text-xs">
			{#if typeof description === 'string'}
				{description}
			{:else}
				{@render description()}
			{/if}
		</p>
	{/if}
</div>
