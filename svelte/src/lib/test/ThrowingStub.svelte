<script lang="ts">
	// Test fixture for DeferredComponent: a feature that throws while rendering.
	let { message = 'render failed' }: { message?: string } = $props();
</script>

{(() => {
	throw new Error(message);
})()}
