<script lang="ts">
	// The footer's credits: what the server credits the project's data to, as the report
	// and the downloads do. Nothing while they cannot be read.
	import { creditHtml, projectAttributionQuery } from '#lib/api/attribution.js';
	import * as m from '#lib/paraglide/messages.js';

	let { projectId, generation }: { projectId: string; generation: string | null } = $props();

	const attribution = projectAttributionQuery(
		() => projectId,
		() => generation
	);
	const credits = $derived(attribution.data?.credits ?? []);
	const words = $derived({
		licence: m.map_credit_licence(),
		licenceNotStated: m.map_credit_licence_not_stated()
	});
</script>

{#if credits.length}
	<div class="min-w-0 [&_a]:underline">
		<h2 class="text-foreground mb-1.5 text-sm font-semibold">{m.profile_footer_sources()}</h2>
		<ul class="space-y-1">
			{#each credits as credit (credit)}
				<!-- eslint-disable-next-line svelte/no-at-html-tags -- creditHtml escapes every word -->
				<li>{@html creditHtml({ ...credit, attribution: credit.name }, words)}</li>
			{/each}
		</ul>
		<details class="mt-2">
			<summary class="w-fit cursor-pointer hover:underline">{m.profile_footer_credits()}</summary>
			<ul class="mt-1.5 space-y-1">
				{#each credits as { attribution, notice } (attribution)}
					<li>{attribution}{notice ? `. ${notice}` : ''}</li>
				{/each}
			</ul>
		</details>
	</div>
{/if}
