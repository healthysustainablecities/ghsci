<script lang="ts">
	import type { HTMLInputAttributes } from 'svelte/elements';
	import { Field } from '#lib/components/ui/field/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';

	// A labelled line of text, or more than one with `rows`.
	let {
		id,
		label,
		hint,
		error,
		value,
		onvalue,
		when = 'input',
		rows,
		...rest
	}: Pick<
		HTMLInputAttributes,
		'placeholder' | 'required' | 'disabled' | 'lang' | 'autocomplete' | 'spellcheck' | 'class'
	> & {
		id?: string;
		label: string;
		hint?: string;
		error?: string | null;
		value: string | null | undefined;
		onvalue: (value: string) => void;
		/** Each key, or once it is left (for a value that is costly to act on). */
		when?: 'input' | 'change';
		rows?: number;
	} = $props();

	const Control = $derived(rows ? Textarea : Input);
	const say = (event: Event) => onvalue((event.currentTarget as HTMLInputElement).value);
</script>

<Field {id} {label} {hint} {error}>
	{#snippet children(control)}
		<Control
			{...rest}
			{...control}
			{rows}
			value={value ?? ''}
			oninput={when === 'input' ? say : undefined}
			onchange={when === 'change' ? say : undefined}
		/>
	{/snippet}
</Field>
