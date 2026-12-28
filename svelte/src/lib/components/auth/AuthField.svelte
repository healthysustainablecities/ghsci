<script lang="ts">
	import type { Snippet } from 'svelte';
	import { FieldError } from '#lib/components/ui/field-error/index.js';
	import { Label } from '#lib/components/ui/label/index.js';

	// A labelled field with its hint and why it was refused. `children` draws the input
	// and gives it what ties the three together.
	let {
		id,
		label,
		hint,
		error,
		children
	}: {
		id: string;
		label: string;
		hint?: string;
		error?: string | null;
		children: Snippet<
			[{ id: string; 'aria-describedby': string | undefined; 'aria-invalid': true | undefined }]
		>;
	} = $props();

	const describedBy = $derived(
		[hint && `${id}-hint`, error && `${id}-error`].filter(Boolean).join(' ') || undefined
	);
</script>

<div class="space-y-2">
	<Label for={id}>{label}</Label>
	{@render children({
		id,
		'aria-describedby': describedBy,
		'aria-invalid': error ? true : undefined
	})}
	{#if hint}
		<p id="{id}-hint" class="text-muted-foreground text-xs">{hint}</p>
	{/if}
	<FieldError id="{id}-error" message={error} />
</div>
