<script lang="ts" generics="T extends string = string">
	import type { ComponentProps } from 'svelte';
	import { Field } from '#lib/components/ui/field/index.js';
	import Select from './select.svelte';

	// A labelled dropdown.
	let {
		label,
		hint,
		value = $bindable(),
		...rest
	}: { label: string; hint?: string } & Omit<ComponentProps<typeof Select<T>>, 'id'> = $props();
</script>

<Field {label} {hint}>
	{#snippet children(control)}<Select {...rest} {...control} bind:value />{/snippet}
</Field>
