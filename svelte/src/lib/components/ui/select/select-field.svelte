<script lang="ts" generics="T extends string = string">
	import type { ComponentProps, Snippet } from 'svelte';
	import { Label } from '#lib/components/ui/label/index.js';
	import Select from './select.svelte';

	// Label + Select + the small grey note underneath. The id is generated, so a
	// dropdown rendered inside an {#each} cannot collide with its siblings.
	//
	// Spacing is fixed at `space-y-2`. A layout that needs something else
	// assembles Label + Select itself.
	let {
		label,
		labelClass,
		description,
		value = $bindable(),
		...selectProps
	}: {
		label: string;
		/** Section headings style their labels; the rest take the default. */
		labelClass?: string;
		/** Plain text, or a snippet when the note needs markup. */
		description?: Snippet | string;
	} & Omit<ComponentProps<typeof Select<T>>, 'id'> = $props();

	const id = $props.id();
</script>

<div class="space-y-2">
	<Label for={id} class={labelClass}>{label}</Label>
	<Select {id} bind:value {...selectProps} />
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
