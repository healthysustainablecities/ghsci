<script lang="ts">
	import { appState } from '$lib/state/app';

	let snapshot = $state<any>(null);
	$effect(() => {
		const u = appState.subscribe((s) => (snapshot = s));
		return () => u();
	});
</script>

<div class="" style="padding:10px;">
	<div class="">Global State</div>
	<pre class=""><code>{JSON.stringify(snapshot, null, 2)}</code></pre>
</div>

<style>
</style>
