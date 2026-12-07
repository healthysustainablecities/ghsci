<script lang="ts">
	import { goto } from '$app/navigation';
	import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
	import { api } from '#lib/api/client.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import type { components } from '#lib/api/schema.js';
	import { problemMessage } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import ConfirmDialog from '#lib/components/ui/confirm-dialog/ConfirmDialog.svelte';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { resetAllClientState } from '#lib/stores/resetAll.js';
	import { formatBytes } from '#lib/utils.js';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { Database, RefreshCw, Trash2 } from '@lucide/svelte';
	import { onMount } from 'svelte';
	import { toast } from 'svelte-sonner';

	type StorageUsage = components['schemas']['StorageUsage'];
	type PendingAction = {
		title: string;
		description: string;
		confirmLabel: string;
		requireText?: string;
		refreshUsage?: boolean;
		run: () => Promise<void>;
	};

	const queryClient = useQueryClient();
	let usage = $state<StorageUsage | null>(null);
	let usageLoading = $state(false);
	let pageError = $state<string | null>(null);
	let notice = $state<string | null>(null);
	let busy = $state(false);
	let listing = $state(false);
	let confirmOpen = $state(false);
	let pending = $state<PendingAction | null>(null);

	const bytesOf = (key: string) => usage?.categories.find((item) => item.key === key)?.bytes ?? 0;
	const downloadsBytes = $derived(bytesOf('downloads'));
	const scratchBytes = $derived(bytesOf('scratch'));

	async function loadUsage() {
		usageLoading = true;
		const { data, error } = await api.GET('/api/v1/system/storage');
		usageLoading = false;
		if (error) {
			pageError = problemMessage(error, 'Could not load storage usage.');
			return;
		}
		usage = data ?? null;
	}

	onMount(loadUsage);

	function ask(action: PendingAction) {
		pageError = null;
		notice = null;
		pending = action;
		confirmOpen = true;
	}

	async function run(action: PendingAction) {
		busy = true;
		pageError = null;
		try {
			await action.run();
			if (action.refreshUsage !== false) await loadUsage();
		} catch (error) {
			pageError = error instanceof Error ? error.message : String(error);
		} finally {
			busy = false;
			pending = null;
		}
	}

	/** How many projects the Clear downloads warning names before "and N more". */
	const LISTED_PROJECTS = 5;

	function namesOf(projects: { name: string }[]): string {
		const shown = projects.slice(0, LISTED_PROJECTS).map((project) => project.name);
		const more = projects.length - shown.length;
		return more > 0 ? `${shown.join(', ')} and ${more} more` : shown.join(', ');
	}

	async function clearDownloads() {
		// Projects reading a source its provider replaces in place may not
		// download the same copy again: they move on only through the update check.
		// The dialog opens whatever the list does: it only warns. While the list
		// loads, the button stays focusable (aria-disabled), so focus stays on it.
		if (listing) return;
		listing = true;
		let stuck: string;
		try {
			const { data: pinned, error } = await api.GET('/api/v1/system/cache/pinned-projects');
			if (error) throw error;
			stuck = pinned?.length
				? ` These projects may need Check for source updates before they can run again: ${namesOf(pinned)}.`
				: '';
		} catch {
			stuck = ' The projects that may need Check for source updates could not be listed.';
		} finally {
			listing = false;
		}
		ask({
			title: 'Clear downloaded sources?',
			description: `Removes cached OSM extracts, population rasters, GTFS and geocoding downloads shared by all projects. The next analysis that needs them downloads them again. This cannot be undone.${stuck}`,
			confirmLabel: 'Clear downloads',
			run: async () => {
				const { error } = await withRecentMfa(() => api.DELETE('/api/v1/system/cache'));
				if (error) throw new Error(problemMessage(error, 'Could not clear downloads.'));
				notice = 'Downloaded sources cleared.';
			}
		});
	}

	function clearScratch() {
		ask({
			title: 'Clear temporary files?',
			description:
				'Removes orphaned run-staging directories and worker logs. Project data is not affected.',
			confirmLabel: 'Clear temporary files',
			run: async () => {
				const { error } = await withRecentMfa(() => api.DELETE('/api/v1/system/scratch'));
				if (error) throw new Error(problemMessage(error, 'Could not clear temporary files.'));
				notice = 'Temporary files cleared.';
			}
		});
	}

	function deleteAllResults() {
		ask({
			title: 'Delete all indicator results?',
			description:
				'Removes computed indicator results from every project while keeping project configuration and prepared data. This cannot be undone.',
			confirmLabel: 'Delete all results',
			requireText: 'DELETE ALL RESULTS',
			run: async () => {
				const { error } = await withRecentMfa(() => api.DELETE('/api/v1/system/indicator-results'));
				if (error) throw new Error(problemMessage(error, 'Could not delete indicator results.'));
				await queryClient.invalidateQueries({ queryKey: queryKeys.projectIndicatorsAll() });
				await queryClient.invalidateQueries({ queryKey: queryKeys.layersAll() });
				notice = 'Indicator results deleted from every project.';
			}
		});
	}

	function factoryReset() {
		ask({
			title: 'Factory reset — delete everything?',
			description:
				'Permanently deletes every project and all caches, downloads, uploads, staging, and lineage data. Accounts and packaged templates are retained. This cannot be undone.',
			confirmLabel: 'Delete everything',
			requireText: 'DELETE EVERYTHING',
			refreshUsage: false,
			run: async () => {
				const { error } = await withRecentMfa(() =>
					api.POST('/api/v1/system/reset', { body: { confirm: 'DELETE EVERYTHING' } })
				);
				if (error) throw new Error(problemMessage(error, 'Could not complete the factory reset.'));

				// Every live project reference became invalid at the same instant.
				resetAllClientState(queryClient);
				toast.success('System reset to an empty state.');
				await goto('/');
			}
		});
	}
</script>

<div class="max-w-3xl space-y-6">
	<header class="space-y-1">
		<h2 class="text-xl font-semibold tracking-tight">System maintenance</h2>
		<p class="text-muted-foreground text-sm">
			Manage deployment-wide storage and data. These controls do not depend on an open project.
		</p>
	</header>

	{#if pageError}
		<div
			class="border-destructive/30 bg-destructive/10 text-destructive rounded-lg border px-4 py-3 text-sm"
		>
			{pageError}
		</div>
	{/if}
	{#if notice}
		<div
			class="border-primary/30 bg-primary/10 text-foreground rounded-lg border px-4 py-3 text-sm"
		>
			{notice}
		</div>
	{/if}

	<section class="bg-card text-card-foreground space-y-4 rounded-xl border p-6 shadow-sm">
		<div class="flex items-center justify-between gap-4">
			<h3 class="flex items-center gap-2 text-base font-semibold tracking-tight">
				<Database class="size-4" aria-hidden="true" /> Storage usage
			</h3>
			<Button variant="outline" size="sm" onclick={loadUsage} disabled={usageLoading || busy}>
				{#if usageLoading}
					<Spinner class="size-4" aria-hidden="true" />
				{:else}
					<RefreshCw class="size-4" aria-hidden="true" />
				{/if}
				Refresh
			</Button>
		</div>
		{#if usage && usage.categories.length > 0}
			<dl class="divide-border divide-y text-sm">
				{#each usage.categories as category (category.key)}
					<div class="flex items-center justify-between py-2">
						<dt class="text-muted-foreground">{category.label}</dt>
						<dd class="font-mono">{formatBytes(category.bytes)}</dd>
					</div>
				{/each}
				<div class="flex items-center justify-between py-2 font-semibold">
					<dt>Total</dt>
					<dd class="font-mono">
						{usage.total_bytes === null ? '—' : formatBytes(usage.total_bytes)}
					</dd>
				</div>
			</dl>
			{#each usage.warnings as warning (warning)}
				<p class="text-destructive text-xs">{warning}</p>
			{/each}
		{:else if !usageLoading}
			<p class="text-muted-foreground text-sm">Storage usage is unavailable.</p>
		{/if}
	</section>

	<section class="bg-card text-card-foreground space-y-5 rounded-xl border p-6 shadow-sm">
		<h3 class="border-b pb-2 text-base font-semibold tracking-tight">Reclaim space</h3>
		<div class="flex items-start justify-between gap-4">
			<div class="space-y-1">
				<p class="text-sm font-medium">Downloaded sources</p>
				<p class="text-muted-foreground text-xs">
					Clear shared OSM, population, GTFS, and geocoding downloads.
				</p>
				{#if downloadsBytes === 0}<p class="text-muted-foreground/70 text-xs italic">
						Nothing to clear.
					</p>{/if}
			</div>
			<Button
				variant="outline"
				size="sm"
				onclick={() => void clearDownloads()}
				disabled={busy || downloadsBytes === 0}
				aria-disabled={listing}
			>
				<Trash2 class="size-4" aria-hidden="true" /> Clear
			</Button>
		</div>
		<div class="flex items-start justify-between gap-4">
			<div class="space-y-1">
				<p class="text-sm font-medium">Temporary files</p>
				<p class="text-muted-foreground text-xs">
					Clear orphaned staging directories and worker logs.
				</p>
				{#if scratchBytes === 0}<p class="text-muted-foreground/70 text-xs italic">
						Nothing to clear.
					</p>{/if}
			</div>
			<Button
				variant="outline"
				size="sm"
				onclick={clearScratch}
				disabled={busy || scratchBytes === 0}
			>
				<Trash2 class="size-4" aria-hidden="true" /> Clear
			</Button>
		</div>
	</section>

	<section class="border-destructive/40 space-y-5 rounded-xl border p-6">
		<h3
			class="text-destructive border-destructive/30 border-b pb-2 text-base font-semibold tracking-tight"
		>
			Danger zone
		</h3>
		<div class="flex items-start justify-between gap-4">
			<div class="space-y-1">
				<p class="text-sm font-medium">Delete all indicator results</p>
				<p class="text-muted-foreground text-xs">
					Remove results from every project while retaining prepared data and configuration.
				</p>
			</div>
			<Button variant="destructive" size="sm" onclick={deleteAllResults} disabled={busy}>
				<Trash2 class="size-4" aria-hidden="true" /> Delete results
			</Button>
		</div>
		<div class="border-destructive/20 flex items-start justify-between gap-4 border-t pt-5">
			<div class="space-y-1">
				<p class="text-sm font-medium">Factory reset</p>
				<p class="text-muted-foreground text-xs">
					Delete every project and all deployment data. Accounts and packaged templates remain.
				</p>
			</div>
			<Button variant="destructive" size="sm" onclick={factoryReset} disabled={busy}>
				<Trash2 class="size-4" aria-hidden="true" /> Delete everything
			</Button>
		</div>
	</section>
</div>

{#if pending}
	<ConfirmDialog
		bind:open={confirmOpen}
		title={pending.title}
		description={pending.description}
		confirmLabel={pending.confirmLabel}
		requireText={pending.requireText}
		onconfirm={() => pending && run(pending)}
	/>
{/if}
