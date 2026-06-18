<script lang="ts">
	import { ClipboardCheck } from '@lucide/svelte';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import type { ProjectReadiness } from '$lib/settings/readiness';

	let { readiness }: { readiness: ProjectReadiness } = $props();
</script>

{#if !readiness.complete}
	<InlineMessage
		variant="warning"
		icon={ClipboardCheck}
		title="Setup incomplete"
		description={`${readiness.completedRequiredCount} of ${readiness.requiredCount} required settings are complete. Finish setup before building the map.`}
		actionHref={readiness.firstMissingHref}
		actionLabel="Continue setup"
	/>
{/if}
