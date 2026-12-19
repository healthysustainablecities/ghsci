<script lang="ts">
	// Test-only: the top bar's read-only run source, drawn by the chip.
	import RunStatusChip from '#lib/components/workflow/RunStatusChip.svelte';
	import { createGlobalRunStatus } from './globalRunStatus.svelte';

	const source = createGlobalRunStatus(() => 'p1');
</script>

<RunStatusChip {source} />
