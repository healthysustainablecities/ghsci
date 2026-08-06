<script lang="ts">
	import { goto } from '$app/navigation';
	import { api } from '$lib/api/client';
	import { queryKeys } from '$lib/api/queryKeys';
	import { deleteProjectAndReconcile } from '$lib/api/projectActions';
	import { projectIndicatorsQuery } from '$lib/api/indicators';
	import { layersManifestQuery } from '$lib/api/layers';
	import type { components } from '$lib/api/schema';
	import { problemMessage } from '$lib/api/submit';
	import ConfigSection from '$lib/components/config/ConfigSection.svelte';
	import { Button } from '$lib/components/ui/button';
	import ConfirmDialog from '$lib/components/ui/confirm-dialog/ConfirmDialog.svelte';
	import { projectStore } from '$lib/stores/project.svelte';
	import { formatBytes } from '$lib/utils';
	import { Database, RefreshCw, RotateCcw, Trash2 } from '@lucide/svelte';
	import { Spinner } from '$lib/components/ui/spinner';
	import { toast } from 'svelte-sonner';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { onMount } from 'svelte';

	type StorageUsage = components['schemas']['StorageUsage'];

	const queryClient = useQueryClient();

	// Reused project-state signals so each button can disable when there's
	// nothing to act on. has_data drives the per-project reset gate; the computed
	// indicators drive the per-project results gate.
	const manifest = layersManifestQuery(() => projectStore.id ?? '');
	const indicators = projectIndicatorsQuery(() => projectStore.id ?? '');

	type IntegrityAudit = components['schemas']['CuratedIntegrityAudit'];

	let usage = $state<StorageUsage | null>(null);
	let usageLoading = $state(false);
	let pageError = $state<string | null>(null);
	let notice = $state<string | null>(null);
	let busy = $state(false);
	// Factory reset re-seeds the built-in example by default (a from-scratch nuke can
	// opt out by unchecking).
	let reseedExamples = $state(true);
	// Curated-integrity audit for the current project (loaded on demand).
	let integrity = $state<IntegrityAudit | null>(null);
	let integrityLoading = $state(false);

	const bytesOf = (key: string) => usage?.categories.find((c) => c.key === key)?.bytes ?? 0;
	const downloadsBytes = $derived(bytesOf('downloads'));
	const scratchBytes = $derived(bytesOf('scratch'));
	const projectDbsBytes = $derived(bytesOf('project_dbs'));
	const hasProjectData = $derived(manifest.data?.has_data ?? false);
	const hasProjectResults = $derived(indicators.data?.items.some((i) => i.computed) ?? false);
	// Repairable = retired-feature observation/relationship rows (Repair retires them).
	// Advisory = choropleth coverage gaps (need a rebuild, NOT fixed by Repair).
	const repairableCount = $derived(
		(integrity?.current_observations_on_retired_features ?? 0) +
			(integrity?.current_relationships_with_retired_endpoints ?? 0)
	);
	const coverageIssues = $derived(
		(integrity?.choropleth_coverage ?? []).filter((c) => c.features_missing_current_value > 0)
	);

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

	function deleteProjectResults() {
		const id = projectStore.id;
		const name = projectStore.config?.name || 'this project';
		if (!id) return;
		ask({
			title: `Delete indicator results for “${name}”?`,
			description:
				'Removes all computed indicator results for this project, keeping its ingested data and configuration. Recompute them from the Indicators page. This cannot be undone.',
			confirmLabel: 'Delete results',
			run: async () => {
				const { error } = await api.DELETE('/api/v1/projects/{project_id}/indicator-results', {
					params: { path: { project_id: id } }
				});
				if (error) throw new Error(problemMessage(error, 'Could not delete indicator results.'));
				await queryClient.invalidateQueries({ queryKey: queryKeys.projectIndicators(id) });
				await queryClient.invalidateQueries({ queryKey: queryKeys.layers(id) });
				notice = `Indicator results for “${name}” deleted — recompute from the Indicators page.`;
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
				'Wipes this project’s ingested features, observations, indicator results, run history and derived artifacts — but keeps its configuration. Re-apply to rebuild it from scratch. This cannot be undone.',
			confirmLabel: 'Reset project data',
			requireText: name,
			run: async () => {
				const { error } = await api.POST('/api/v1/projects/{project_id}/reset', {
					params: { path: { project_id: id } }
				});
				if (error) throw new Error(problemMessage(error, 'Could not reset the project.'));
				await queryClient.invalidateQueries({ queryKey: queryKeys.projects() });
				await queryClient.invalidateQueries({ queryKey: queryKeys.projectIndicators(id) });
				await queryClient.invalidateQueries({ queryKey: queryKeys.layers(id) });
				notice = `“${name}” data reset — re-apply from Explore to rebuild.`;
			}
		});
	}

	function deleteAllResults() {
		ask({
			title: 'Delete ALL indicator results?',
			description:
				'Removes every computed indicator result across all projects, keeping ingested data and configuration. Each project can recompute from its Indicators page. This cannot be undone.',
			confirmLabel: 'Delete all results',
			requireText: 'DELETE ALL RESULTS',
			run: async () => {
				const { error } = await api.DELETE('/api/v1/system/indicator-results');
				if (error) throw new Error(problemMessage(error, 'Could not delete indicator results.'));
				await queryClient.invalidateQueries({ queryKey: queryKeys.projectIndicatorsAll() });
				await queryClient.invalidateQueries({ queryKey: queryKeys.layersAll() });
				notice = 'All indicator results deleted across every project.';
			}
		});
	}

	function deleteProject() {
		const id = projectStore.id;
		const name = projectStore.config?.name || 'this project';
		if (!id) return;
		ask({
			title: `Delete project “${name}”?`,
			description:
				'Permanently deletes this project — its configuration, ingested data, indicator results and derived artifacts. (Built-in examples are protected.) This cannot be undone.',
			confirmLabel: 'Delete project',
			requireText: name,
			run: async () => {
				await deleteProjectAndReconcile(id, name, queryClient);
				// This route is scoped to a project that no longer exists. close() only
				// clears the store; the address has to move too, or the project layout
				// re-opens this id and open()'s 404 path seeds AND SAVES a draft —
				// resurrecting the row we just deleted. Toast, not `notice`: the page
				// unmounts.
				toast.success(`Project “${name}” deleted.`);
				await goto('/');
			}
		});
	}

	function factoryReset() {
		ask({
			title: 'Factory reset — delete everything?',
			description: reseedExamples
				? 'Permanently deletes ALL projects, caches, downloads, uploads, staging and lineage files, and logically empties the global database (its file is retained — use the offline reset command to remove it). The built-in Las Palmas example is recreated. This cannot be undone.'
				: 'Permanently deletes ALL projects, caches, downloads, uploads, staging and lineage files, and logically empties the global database (its file is retained — use the offline reset command to remove it), leaving an empty system. This cannot be undone.',
			confirmLabel: 'Delete everything',
			requireText: 'DELETE EVERYTHING',
			run: async () => {
				const { error } = await api.POST('/api/v1/system/reset', {
					body: { reseed_builtin_examples: reseedExamples }
				});
				if (error) throw new Error(problemMessage(error, 'Could not complete the factory reset.'));
				if (projectStore.id) projectStore.close();
				await queryClient.invalidateQueries({ queryKey: queryKeys.projects() });
				// Same dead address as delete above — every project is gone now.
				toast.success(
					reseedExamples
						? 'System reset to first-run state (built-in example recreated).'
						: 'System reset to an empty state.'
				);
				await goto('/');
			}
		});
	}

	async function checkIntegrity() {
		const id = projectStore.id;
		if (!id) return;
		pageError = null;
		integrityLoading = true;
		const { data, error } = await api.GET('/api/v1/projects/{project_id}/curated-integrity', {
			params: { path: { project_id: id } }
		});
		integrityLoading = false;
		if (error) {
			pageError = problemMessage(error, 'Could not audit curated integrity.');
			return;
		}
		integrity = data ?? null;
	}

	function repairIntegrity() {
		const id = projectStore.id;
		if (!id) return;
		ask({
			title: 'Repair curated integrity?',
			description:
				'Retires observation and relationship rows that point at retired features. This does NOT rebuild choropleth coverage gaps — re-apply the project to regenerate authoritative values. This cannot be undone.',
			confirmLabel: 'Repair',
			run: async () => {
				const { data, error } = await api.POST(
					'/api/v1/projects/{project_id}/curated-integrity/repair',
					{ params: { path: { project_id: id } } }
				);
				if (error) throw new Error(problemMessage(error, 'Could not repair curated integrity.'));
				integrity = data ?? null;
				await queryClient.invalidateQueries({ queryKey: queryKeys.layers(id) });
				await queryClient.invalidateQueries({ queryKey: queryKeys.projectIndicators(id) });
				notice = 'Curated integrity repaired.';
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
					{#if usageLoading}<Spinner class="size-4" aria-hidden="true" />{:else}<RefreshCw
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
						<dd class="font-mono">
							{usage.total_bytes === null ? '—' : formatBytes(usage.total_bytes)}
						</dd>
					</div>
				</dl>
				{#each usage.warnings as w (w)}
					<p class="text-destructive text-xs">{w}</p>
				{/each}
				<p class="text-muted-foreground/70 text-xs">
					The global database is logically emptied by a factory reset (its file is retained); only
					the offline reset command removes it.
				</p>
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
					{#if downloadsBytes === 0}
						<p class="text-muted-foreground/70 text-xs italic">Nothing to clear.</p>
					{/if}
				</div>
				<Button
					variant="outline"
					size="sm"
					onclick={clearDownloads}
					disabled={busy || downloadsBytes === 0}
				>
					<Trash2 class="size-4" /> Clear
				</Button>
			</div>
			<div class="flex items-start justify-between gap-4">
				<div class="space-y-1">
					<p class="text-sm font-medium">Clear temporary files</p>
					<p class="text-muted-foreground text-xs">
						Removes orphaned run-staging directories and worker logs. No project data is affected.
					</p>
					{#if scratchBytes === 0}
						<p class="text-muted-foreground/70 text-xs italic">Nothing to clear.</p>
					{/if}
				</div>
				<Button
					variant="outline"
					size="sm"
					onclick={clearScratch}
					disabled={busy || scratchBytes === 0}
				>
					<Trash2 class="size-4" /> Clear
				</Button>
			</div>
		</div>

		<!-- Curated integrity -->
		<div class="bg-card text-card-foreground space-y-4 rounded-xl border p-6 shadow-sm">
			<div class="flex items-center justify-between">
				<h3 class="text-md font-bold tracking-tight">Curated integrity</h3>
				<Button
					variant="outline"
					size="sm"
					onclick={checkIntegrity}
					disabled={integrityLoading || !projectStore.id}
				>
					{#if integrityLoading}<Spinner class="size-4" aria-hidden="true" />{:else}<RefreshCw
							class="size-4"
						/>{/if}
					Check
				</Button>
			</div>
			{#if !projectStore.id}
				<p class="text-muted-foreground text-sm">Open a project to audit its curated data.</p>
			{:else if integrity}
				<dl class="divide-border divide-y text-sm">
					<div class="flex items-center justify-between py-2">
						<dt class="text-muted-foreground">Observations on retired features</dt>
						<dd class="font-mono">{integrity.current_observations_on_retired_features}</dd>
					</div>
					<div class="flex items-center justify-between py-2">
						<dt class="text-muted-foreground">Relationships with retired endpoints</dt>
						<dd class="font-mono">{integrity.current_relationships_with_retired_endpoints}</dd>
					</div>
				</dl>
				{#if coverageIssues.length > 0}
					<div class="space-y-1">
						<p class="text-sm font-medium">Coverage gaps (advisory)</p>
						<p class="text-muted-foreground text-xs">
							These require a rebuild (re-apply the project) — Repair does not fix them.
						</p>
						<ul class="text-muted-foreground list-disc pl-5 text-xs">
							{#each coverageIssues as c (c.type_slug + c.attribute_key)}
								<li>
									{c.type_slug} · {c.attribute_key}: {c.features_missing_current_value}/{c.current_features}
									missing
								</li>
							{/each}
						</ul>
					</div>
				{/if}
				{#if repairableCount > 0}
					<Button variant="destructive" size="sm" onclick={repairIntegrity} disabled={busy}>
						<Trash2 class="size-4" /> Repair {repairableCount} row{repairableCount === 1 ? '' : 's'}
					</Button>
				{:else}
					<p class="text-muted-foreground/70 text-xs italic">No repairable issues found.</p>
				{/if}
			{:else}
				<p class="text-muted-foreground text-sm">
					Run a check to audit retired-feature rows and choropleth coverage.
				</p>
			{/if}
		</div>

		<!-- Destructive zone -->
		<div class="border-destructive/40 space-y-4 rounded-xl border p-6">
			<h3
				class="text-destructive text-md font-bold tracking-tight border-b border-destructive/30 pb-2"
			>
				Danger zone
			</h3>

			<!-- Current project -->
			<div class="flex items-start justify-between gap-4">
				<div class="space-y-1">
					<p class="text-sm font-medium">Delete this project’s indicator results</p>
					<p class="text-muted-foreground text-xs">
						{#if !projectStore.id}
							Open a project first.
						{:else if !hasProjectResults}
							No computed indicator results to delete.
						{:else}
							Removes computed results for “{projectStore.config?.name || 'this project'}”. Keeps
							ingested data — recompute from the Indicators page.
						{/if}
					</p>
				</div>
				<Button
					variant="destructive"
					size="sm"
					onclick={deleteProjectResults}
					disabled={busy || !projectStore.id || !hasProjectResults}
				>
					<Trash2 class="size-4" />
				</Button>
			</div>
			<div class="flex items-start justify-between gap-4">
				<div class="space-y-1">
					<p class="text-sm font-medium">Reset current project’s data</p>
					<p class="text-muted-foreground text-xs">
						{#if !projectStore.id}
							Open a project first to reset its data.
						{:else if !hasProjectData}
							Nothing built yet — nothing to reset.
						{:else}
							Wipes “{projectStore.config?.name || 'this project'}”’s ingested data but keeps its
							configuration. Re-apply to rebuild.
						{/if}
					</p>
				</div>
				<Button
					variant="destructive"
					size="sm"
					onclick={resetProject}
					disabled={busy || !projectStore.id || !hasProjectData}
				>
					<RotateCcw class="size-4" />
				</Button>
			</div>
			<div class="flex items-start justify-between gap-4">
				<div class="space-y-1">
					<p class="text-sm font-medium">Delete this project</p>
					<p class="text-muted-foreground text-xs">
						{#if !projectStore.id}
							Open a project first to delete it.
						{:else}
							Permanently removes “{projectStore.config?.name || 'this project'}” entirely — its
							configuration, data and results. Built-in examples are protected.
						{/if}
					</p>
				</div>
				<Button
					variant="destructive"
					size="sm"
					onclick={deleteProject}
					disabled={busy || !projectStore.id}
				>
					<Trash2 class="size-4" />
				</Button>
			</div>

			<!-- System-wide -->
			<div class="flex items-start justify-between gap-4 border-t border-destructive/20 pt-4">
				<div class="space-y-1">
					<p class="text-sm font-medium">Delete ALL indicator results</p>
					<p class="text-muted-foreground text-xs">
						Removes computed indicator results for every project. Keeps ingested data — each project
						can recompute.
					</p>
					{#if projectDbsBytes === 0}
						<p class="text-muted-foreground/70 text-xs italic">No projects with data.</p>
					{/if}
				</div>
				<Button
					variant="destructive"
					size="sm"
					onclick={deleteAllResults}
					disabled={busy || projectDbsBytes === 0}
				>
					<Trash2 class="size-4" />
				</Button>
			</div>
			<div class="flex items-start justify-between gap-4">
				<div class="space-y-1">
					<p class="text-sm font-medium">Factory reset</p>
					<p class="text-muted-foreground text-xs">
						Deletes ALL projects, caches, downloads, uploads, staging and lineage, and logically
						empties the global database (its file is retained). Removing the database file itself is
						the offline reset command.
					</p>
					<label class="text-muted-foreground flex items-center gap-2 text-xs">
						<input type="checkbox" bind:checked={reseedExamples} />
						Re-seed the built-in Las Palmas example
					</label>
				</div>
				<Button variant="destructive" size="sm" onclick={factoryReset} disabled={busy}>
					<Trash2 class="size-4" />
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
