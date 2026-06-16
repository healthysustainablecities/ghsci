<script lang="ts">
	import { onMount } from 'svelte';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { Database, Download, Trash2, RotateCcw, RefreshCw, Loader2 } from '@lucide/svelte';
	import ConfigSection from '$lib/components/config/ConfigSection.svelte';
	import ConfirmDialog from '$lib/components/ui/confirm-dialog/ConfirmDialog.svelte';
	import { Button } from '$lib/components/ui/button';
	import { api } from '$lib/api/client';
	import { problemMessage } from '$lib/api/submit';
	import { projectStore } from '$lib/stores/project.svelte';
	import { formatBytes } from '$lib/utils';
	import type { components } from '$lib/api/schema';

	type StorageUsage = components['schemas']['StorageUsage'];

	const queryClient = useQueryClient();

	let usage = $state<StorageUsage | null>(null);
	let usageLoading = $state(false);
	let pageError = $state<string | null>(null);
	let notice = $state<string | null>(null);
	let busy = $state(false);

	// One ConfirmDialog instance, driven by a pending-action descriptor.
	type PendingAction = {
		title: string;
		description: string;
		confirmLabel: string;
		requireText?: string;
		run: () => Promise<void>;
	};
	let confirmOpen = $state(false);
	let pending = $state<PendingAction | null>(null);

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
		confirmOpen = false;
		busy = true;
		pageError = null;
		try {
			await action.run();
			await loadUsage();
		} catch (e) {
			pageError = e instanceof Error ? e.message : String(e);
		} finally {
			busy = false;
			pending = null;
		}
	}

	function clearDownloads() {
		ask({
			title: 'Clear downloaded sources?',
			description:
				'Removes all cached OSM extracts, population rasters, GTFS and geocoding downloads shared across projects. The next apply re-downloads them. This cannot be undone.',
			confirmLabel: 'Clear downloads',
			run: async () => {
				const { error } = await api.DELETE('/api/v1/system/cache');
				if (error) throw new Error(problemMessage(error, 'Could not clear downloads.'));
				notice = 'Downloaded sources cleared — the next apply will re-download fresh data.';
			}
		});
	}

	function clearScratch() {
		ask({
			title: 'Clear temporary files?',
			description:
				'Removes orphaned run-staging directories and worker logs. No project data is affected.',
			confirmLabel: 'Clear temp files',
			run: async () => {
				const { error } = await api.DELETE('/api/v1/system/scratch');
				if (error) throw new Error(problemMessage(error, 'Could not clear temporary files.'));
				notice = 'Temporary files cleared.';
			}
		});
	}

	function resetProject() {
		const id = projectStore.id;
		const name = projectStore.config?.name || 'this project';
		if (!id) return;
		ask({
			title: `Reset data for “${name}”?`,
			description:
				'Wipes this project’s ingested features, observations, indicator results and derived artifacts — but keeps its configuration. Re-apply to rebuild it from scratch. This cannot be undone.',
			confirmLabel: 'Reset project data',
			run: async () => {
				const { error } = await api.POST('/api/v1/projects/{project_id}/reset', {
					params: { path: { project_id: id } }
				});
				if (error) throw new Error(problemMessage(error, 'Could not reset the project.'));
				await queryClient.invalidateQueries({ queryKey: ['projects'] });
				notice = `“${name}” data reset — re-apply from Explore to rebuild.`;
			}
		});
	}

	function factoryReset() {
		ask({
			title: 'Factory reset — delete everything?',
			description:
				'Permanently deletes ALL projects, databases, caches and downloaded data, returning the system to its first-run state. This cannot be undone.',
			confirmLabel: 'Delete everything',
			requireText: 'DELETE EVERYTHING',
			run: async () => {
				const { error } = await api.POST('/api/v1/system/reset');
				if (error) throw new Error(problemMessage(error, 'Could not complete the factory reset.'));
				if (projectStore.id) projectStore.close();
				await queryClient.invalidateQueries({ queryKey: ['projects'] });
				notice = 'System reset to first-run state.';
			}
		});
	}
</script>

<svelte:head>
	<title>Maintenance — GHSCI</title>
</svelte:head>

<ConfigSection
	title="Maintenance & Cleanup"
	description="Inspect disk usage and reclaim space. Clearing downloads forces fresh data on the next apply — useful when cached source data looks stale or incomplete."
	error={pageError}
>
	<div class="space-y-6 max-w-2xl">
		{#if notice}
			<div
				class="border-primary/30 bg-primary/10 text-foreground rounded-lg border px-4 py-3 text-sm"
			>
				{notice}
			</div>
		{/if}

		<!-- Storage overview -->
		<div class="bg-card text-card-foreground space-y-4 rounded-xl border p-6 shadow-sm">
			<div class="flex items-center justify-between">
				<h3 class="flex items-center gap-2 text-md font-bold tracking-tight">
					<Database class="size-4" /> Storage usage
				</h3>
				<Button variant="outline" size="sm" onclick={loadUsage} disabled={usageLoading}>
					{#if usageLoading}<Loader2 class="size-4 animate-spin" />{:else}<RefreshCw
							class="size-4"
						/>{/if}
					Refresh
				</Button>
			</div>
			{#if usage && usage.categories.length > 0}
				<dl class="divide-border divide-y text-sm">
					{#each usage.categories as cat (cat.key)}
						<div class="flex items-center justify-between py-2">
							<dt class="text-muted-foreground">{cat.label}</dt>
							<dd class="font-mono">{formatBytes(cat.bytes)}</dd>
						</div>
					{/each}
					<div class="flex items-center justify-between py-2 font-semibold">
						<dt>Total</dt>
						<dd class="font-mono">{formatBytes(usage.total_bytes)}</dd>
					</div>
				</dl>
			{:else if !usageLoading}
				<p class="text-muted-foreground text-sm">
					Storage usage is unavailable for this deployment.
				</p>
			{/if}
		</div>

		<!-- Safe cleanups -->
		<div class="bg-card text-card-foreground space-y-4 rounded-xl border p-6 shadow-sm">
			<h3 class="text-md font-bold tracking-tight border-b pb-2">Reclaim space</h3>
			<div class="flex items-start justify-between gap-4">
				<div class="space-y-1">
					<p class="text-sm font-medium">Clear downloaded sources</p>
					<p class="text-muted-foreground text-xs">
						Removes cached OSM, population, GTFS and geocoding downloads. Forces a fresh download on
						the next apply.
					</p>
				</div>
				<Button variant="outline" size="sm" onclick={clearDownloads} disabled={busy}>
					<Download class="size-4" /> Clear
				</Button>
			</div>
			<div class="flex items-start justify-between gap-4">
				<div class="space-y-1">
					<p class="text-sm font-medium">Clear temporary files</p>
					<p class="text-muted-foreground text-xs">
						Removes orphaned run-staging directories and worker logs. No project data is affected.
					</p>
				</div>
				<Button variant="outline" size="sm" onclick={clearScratch} disabled={busy}>
					<Trash2 class="size-4" /> Clear
				</Button>
			</div>
		</div>

		<!-- Destructive zone -->
		<div class="border-destructive/40 space-y-4 rounded-xl border p-6">
			<h3
				class="text-destructive text-md font-bold tracking-tight border-b border-destructive/30 pb-2"
			>
				Danger zone
			</h3>
			<div class="flex items-start justify-between gap-4">
				<div class="space-y-1">
					<p class="text-sm font-medium">Reset current project’s data</p>
					<p class="text-muted-foreground text-xs">
						{#if projectStore.id}
							Wipes “{projectStore.config?.name || 'this project'}”’s ingested data but keeps its
							configuration. Re-apply to rebuild.
						{:else}
							Open a project first to reset its data.
						{/if}
					</p>
				</div>
				<Button
					variant="destructive"
					size="sm"
					onclick={resetProject}
					disabled={busy || !projectStore.id}
				>
					<RotateCcw class="size-4" /> Reset data
				</Button>
			</div>
			<div class="flex items-start justify-between gap-4">
				<div class="space-y-1">
					<p class="text-sm font-medium">Factory reset</p>
					<p class="text-muted-foreground text-xs">
						Deletes ALL projects, databases, caches and downloads. Returns the system to first-run
						state.
					</p>
				</div>
				<Button variant="destructive" size="sm" onclick={factoryReset} disabled={busy}>
					<Trash2 class="size-4" /> Reset everything
				</Button>
			</div>
		</div>
	</div>
</ConfigSection>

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
