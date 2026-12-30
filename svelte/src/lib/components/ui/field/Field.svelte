<script lang="ts" module>
	/** What the control takes, so that its name, hint and error are read with it. */
	export type FieldControl = {
		id: string;
		'aria-describedby': string | undefined;
		'aria-invalid': true | undefined;
	};
</script>

<script lang="ts">
	import type { Snippet } from 'svelte';
	import { FieldError } from '#lib/components/ui/field-error/index.js';
	import { HelpHint } from '#lib/components/ui/help-hint/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { cn } from '#lib/utils.js';

	// Every labelled field of the app: its name, its hint and why it was refused, around
	// any control. `children` draws the control and gives it what ties them together.
	const uid = $props.id();
	let {
		id = uid,
		label,
		about,
		hint,
		error,
		inline = false,
		group = false,
		notes,
		class: className,
		children
	}: {
		id?: string;
		label: string;
		/** An explanation behind an info button beside the name. */
		about?: string;
		hint?: string;
		error?: string | null;
		/** The control at the end of the label's line, as for a switch. */
		inline?: boolean;
		/** Several controls under one name, which `{id}-label` holds: nothing to click. */
		group?: boolean;
		/** Under the hint. */
		notes?: Snippet;
		class?: string;
		children: Snippet<[FieldControl]>;
	} = $props();

	const control = $derived<FieldControl>({
		// A group's own id is on the group.
		id: group ? `${id}-control` : id,
		'aria-describedby':
			[hint && `${id}-hint`, error && `${id}-error`].filter(Boolean).join(' ') || undefined,
		'aria-invalid': error ? true : undefined
	});
</script>

<div
	class={cn('space-y-2', className)}
	{...group && {
		id,
		role: 'group',
		// Where a link to it leads.
		tabindex: -1,
		'aria-labelledby': `${id}-label`,
		'aria-describedby': control['aria-describedby']
	}}
>
	<div class={inline ? 'flex min-h-8 items-center justify-between gap-3' : 'space-y-2'}>
		{#if group}
			<p id="{id}-label" class="text-sm leading-none font-medium">{label}</p>
		{:else}
			<span class="flex items-center gap-1">
				<Label id="{id}-label" for={id}>{label}</Label>
				{#if about}<HelpHint content={about} class="pointer-coarse:-my-2" />{/if}
			</span>
		{/if}
		{@render children(control)}
	</div>
	{#if hint}
		<p id="{id}-hint" class="text-muted-foreground text-xs">{hint}</p>
	{/if}
	<FieldError id="{id}-error" message={error} />
	{@render notes?.()}
</div>
