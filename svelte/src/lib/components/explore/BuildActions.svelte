<script lang="ts">
	import { MoreHorizontal, RefreshCw, RotateCw } from '@lucide/svelte';
	import { Button } from '$lib/components/ui/button';
	import ConfirmDialog from '$lib/components/ui/confirm-dialog/ConfirmDialog.svelte';

	let {
		disabled = false,
		onRebuild,
		onRefreshSources
	}: {
		disabled?: boolean;
		onRebuild: () => void;
		onRefreshSources: () => void;
	} = $props();

	let menuOpen = $state(false);
	let confirmOpen = $state(false);

	function requestRefreshSources(): void {
		menuOpen = false;
		confirmOpen = true;
	}

	function confirmRefreshSources(): void {
		onRefreshSources();
	}
</script>

<div class="relative flex items-center gap-1.5">
	<Button
		variant="outline"
		size="sm"
		class="gap-1.5"
		onclick={onRebuild}
		{disabled}
		title="Re-run the map pipeline with the current configuration, reusing cached sources"
	>
		<RotateCw class="size-3.5" /> Rebuild map
	</Button>
	<Button
		variant="ghost"
		size="icon-sm"
		onclick={() => (menuOpen = !menuOpen)}
		{disabled}
		aria-label="More build actions"
		aria-expanded={menuOpen}
		title="More build actions"
	>
		<MoreHorizontal class="size-3.5" />
	</Button>

	{#if menuOpen}
		<div
			class="bg-popover text-popover-foreground border-border absolute top-[calc(100%+0.5rem)] right-0 z-50 w-64 rounded-lg border p-1 shadow-lg"
			role="menu"
			aria-label="Build actions"
		>
			<button
				type="button"
				class="hover:bg-muted flex w-full items-start gap-2 rounded-md px-2 py-2 text-left text-sm"
				role="menuitem"
				onclick={requestRefreshSources}
			>
				<RefreshCw class="mt-0.5 size-3.5 shrink-0" />
				<span>
					<span class="block font-medium">Refresh sources and rebuild</span>
					<span class="text-muted-foreground block text-xs">
						Re-download upstream data before rebuilding.
					</span>
				</span>
			</button>
		</div>
	{/if}
</div>

<ConfirmDialog
	bind:open={confirmOpen}
	title="Refresh source data?"
	description="This rebuild may take longer and can pull newer upstream source snapshots. Use it when you intentionally want to refresh external data, not just regenerate the map."
	confirmLabel="Refresh and rebuild"
	destructive={false}
	onconfirm={confirmRefreshSources}
/>
