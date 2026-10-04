<script lang="ts" generics="Props extends object">
	import { onMount, type Component, type Snippet } from 'svelte';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { RenderFailure } from '#lib/components/ui/render-failure/index.js';

	let {
		load,
		props,
		failureTitle,
		loadingMessage = 'Loading…',
		pending
	}: {
		load: () => Promise<{ default: Component<Props> }>;
		props: Props;
		failureTitle: string;
		loadingMessage?: string;
		pending?: Snippet;
	} = $props();

	let implementation = $state<Promise<{ default: Component<Props> }> | null>(null);

	function activate(): void {
		implementation = load();
	}

	onMount(activate);
</script>

{#if implementation}
	{#await implementation}
		{#if pending}
			{@render pending()}
		{:else}
			<LoadingState message={loadingMessage} />
		{/if}
	{:then module}
		{@const Implementation = module.default}
		<!-- A feature that throws while rendering fails in place, like one whose
			 chunk failed to load: the rest of the page keeps working. -->
		<svelte:boundary onerror={(error) => console.error(`${failureTitle}:`, error)}>
			<Implementation {...props} />
			{#snippet failed(error, reset)}
				<RenderFailure title={failureTitle} {error} {reset} />
			{/snippet}
		</svelte:boundary>
	{:catch error}
		<RenderFailure title={failureTitle} {error} reset={activate} />
	{/await}
{:else if pending}
	{@render pending()}
{:else}
	<LoadingState message={loadingMessage} />
{/if}
