<script lang="ts">
	import type { RunStatusSource } from '#lib/workflow/runStatus.js';
	import RunStatusChip from './RunStatusChip.svelte';

	let { source, variant = 'popover' }: { source: RunStatusSource; variant?: 'popover' | 'sheet' } =
		$props();
</script>

<div class="p-4">
	<RunStatusChip {source} {variant} />
</div>
