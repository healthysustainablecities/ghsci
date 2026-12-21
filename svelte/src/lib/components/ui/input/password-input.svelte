<script lang="ts">
	// A password field with a Show/Hide button, so a typo is seen when it is
	// made rather than at the next sign-in.
	import type { HTMLInputAttributes } from 'svelte/elements';
	import * as m from '#lib/paraglide/messages.js';
	import Input from './input.svelte';

	let {
		value = $bindable(''),
		id,
		...rest
	}: Omit<HTMLInputAttributes, 'type' | 'files' | 'value'> & {
		id: string;
		value?: string;
	} = $props();

	let shown = $state(false);
</script>

<div class="relative">
	<Input
		{...rest}
		{id}
		type={shown ? 'text' : 'password'}
		bind:value
		class="pr-14"
		autocapitalize="off"
		autocorrect="off"
		spellcheck="false"
	/>
	<button
		type="button"
		class="text-muted-foreground hover:text-foreground focus-visible:ring-ring absolute inset-y-0 right-0 rounded-lg px-2.5 text-xs outline-hidden focus-visible:ring-2"
		aria-label={shown ? m.password_hide_label() : m.password_show_label()}
		aria-controls={id}
		onclick={() => (shown = !shown)}
	>
		{shown ? m.password_hide() : m.password_show()}
	</button>
</div>
