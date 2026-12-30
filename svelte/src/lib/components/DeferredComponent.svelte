<script lang="ts" module>
	/** What each `load` brought. A `load` declared once (in a module script) is in place at
	 *  once the next time, with no frame of its pending state. */
	const loaded = new WeakMap<object, { default: unknown }>();
</script>

<script lang="ts" generics="Props extends object">
	import type { Component, Snippet } from 'svelte';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { RenderFailure } from '#lib/components/ui/render-failure/index.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		load,
		props,
		failureTitle,
		loadingMessage = m.loading(),
		pending,
		failureClass
	}: {
		load: () => Promise<{ default: Component<Props> }>;
		props: Props;
		failureTitle: string;
		loadingMessage?: string;
		pending?: Snippet;
		/** Where the failure is shown, for a component that places itself. */
		failureClass?: string;
	} = $props();

	type Module = { default: Component<Props> };

	function start(): Module | Promise<Module> {
		const from = load;
		const known = loaded.get(from) as Module | undefined;
		if (known) return known;
		return from().then((module) => {
			loaded.set(from, module);
			return module;
		});
	}

	let implementation = $state.raw(start());

	function activate(): void {
		implementation = start();
	}
</script>

{#snippet failure(error: unknown, reset: () => void)}
	<div class={failureClass}><RenderFailure title={failureTitle} {error} {reset} /></div>
{/snippet}

{#await implementation}
	{#if pending}
		{@render pending()}
	{:else}
		<LoadingState message={loadingMessage} />
	{/if}
{:then module}
	{const Implementation = $derived(module.default)}
	<!-- A feature that throws while rendering fails in place, like one whose
		 chunk failed to load: the rest of the page keeps working. -->
	<svelte:boundary onerror={(error) => console.error(`${failureTitle}:`, error)}>
		<Implementation {...props} />
		{#snippet failed(error, reset)}
			{@render failure(error, reset)}
		{/snippet}
	</svelte:boundary>
{:catch error}
	{@render failure(error, activate)}
{/await}
