<script lang="ts">
	import { goto } from '$app/navigation';
	import { api } from '#lib/api/client.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import { deleteProjectAndReconcile } from '#lib/api/projectActions.js';
	import { projectIndicatorsQuery } from '#lib/api/indicators.js';
	import { layersManifestQuery } from '#lib/api/layers.js';
	import type { components } from '#lib/api/schema.js';
	import { problemMessage } from '#lib/api/submit.js';
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import ConfirmDialog from '#lib/components/ui/confirm-dialog/ConfirmDialog.svelte';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { RefreshCw, RotateCcw, Trash2 } from '@lucide/svelte';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { toast } from 'svelte-sonner';
	import { useQueryClient } from '@tanstack/svelte-query';

	const queryClient = useQueryClient();

	// Reused project-state signals so each button can disable when there's
	// nothing to act on. has_data drives the per-project reset gate; the computed
	// indicators drive the per-project results gate.
	const manifest = layersManifestQuery(() => projectStore.id ?? '');
	const indicators = projectIndicatorsQuery(() => projectStore.id ?? '');

	type IntegrityAudit = components['schemas']['CuratedIntegrityAudit'];

	let pageError = $state<string | null>(null);
	let notice = $state<string | null>(null);
	let busy = $state(false);
	// Curated-integrity audit for the current project (loaded on demand).
	let integrity = $state<IntegrityAudit | null>(null);
	let integrityLoading = $state(false);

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
		} catch (e) {
			pageError = e instanceof Error ? e.message : String(e);
		} finally {
			busy = false;
			pending = null;
		}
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
	title="Maintenance"
	description="Audit, reset, or delete data belonging to this project. Deployment-wide storage and reset controls are available in Administration."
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
