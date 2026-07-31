<script lang="ts">
	// Compatibility redirect. Explore, Indicators and Results were three
	// destinations for ONE workflow — configure, run, read, change a setting, run
	// again. They are one Analysis workspace now. Kept so existing bookmarks and
	// in-flight links resolve; delete after one release.
	import { goto } from '$app/navigation';
	$effect(() => {
		goto('/analysis', { replaceState: true });
	});
</script>
