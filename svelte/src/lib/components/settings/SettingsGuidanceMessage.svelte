<script lang="ts">
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import type { ReadinessSection } from '$lib/settings/readiness';

	let { section = null }: { section?: ReadinessSection | null } = $props();
</script>

{#if section && section.guidanceTitle}
	<InlineMessage
		variant="warning"
		title={section.guidanceTitle}
		description={section.guidanceMessage}
	/>
{/if}
