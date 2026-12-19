<script lang="ts">
	// The top bar's run chip, loaded only on the pages that show it: every page's
	// first download carries the bar, and the chip (its summary, sheet and the
	// read-only run source) is no part of a sign-in, admin or preferences page.
	import RunStatusChip from '#lib/components/workflow/RunStatusChip.svelte';
	import { createGlobalRunStatus } from '#lib/workflow/globalRunStatus.svelte.js';
	import { runStatusSource } from '#lib/workflow/runStatusSource.svelte.js';
	import { projectStore } from '#lib/stores/project.svelte.js';

	let { wide }: { wide: boolean } = $props();

	// A page that owns the run (Analysis) registers a source with its real
	// actions; elsewhere a read-only one routes them there.
	const globalRun = createGlobalRunStatus(() => projectStore.id || null);
	const source = $derived(runStatusSource.current ?? globalRun);
</script>

<RunStatusChip {source} variant={wide ? 'popover' : 'sheet'} dotOnly={!wide} class="min-w-0" />
