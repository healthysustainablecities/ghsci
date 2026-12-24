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
	import * as m from '#lib/paraglide/messages.js';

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
	const unreadable = $derived(integrity?.unreadable_grid_layers ?? []);
	const LAYER_PROBLEM = {
		missing: m.maintenance_layer_missing,
		damaged: m.maintenance_layer_damaged,
		other_grid: m.maintenance_layer_other_grid
	};
	// Repairable = retired-feature observation/relationship rows (Repair retires them)
	// and damaged grid files (Repair removes them, the next run makes them again).
	// Advisory = choropleth coverage gaps (need a rebuild, NOT fixed by Repair).
	const repairableCount = $derived(
		(integrity?.current_observations_on_retired_features ?? 0) +
			(integrity?.current_relationships_with_retired_endpoints ?? 0) +
			unreadable.filter((layer) => layer.problem === 'damaged').length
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
		const name = projectStore.config?.name || m.maintenance_this_project();
		if (!id) return;
		ask({
			title: m.maintenance_results_confirm_title({ name }),
			description: m.maintenance_results_confirm_description(),
			confirmLabel: m.maintenance_results_confirm(),
			run: async () => {
				const { error } = await api.DELETE('/api/v1/projects/{project_id}/indicator-results', {
					params: { path: { project_id: id } }
				});
				if (error) throw new Error(problemMessage(error, m.maintenance_results_failed()));
				await queryClient.invalidateQueries({ queryKey: queryKeys.projectIndicators(id) });
				await queryClient.invalidateQueries({ queryKey: queryKeys.layers(id) });
				notice = m.maintenance_results_deleted({ name });
			}
		});
	}

	function resetProject() {
		const id = projectStore.id;
		const name = projectStore.config?.name || m.maintenance_this_project();
		if (!id) return;
		ask({
			title: m.maintenance_reset_confirm_title({ name }),
			description: m.maintenance_reset_confirm_description(),
			confirmLabel: m.maintenance_reset_confirm(),
			requireText: name,
			run: async () => {
				const { error } = await api.POST('/api/v1/projects/{project_id}/reset', {
					params: { path: { project_id: id } }
				});
				if (error) throw new Error(problemMessage(error, m.maintenance_reset_failed()));
				await queryClient.invalidateQueries({ queryKey: queryKeys.projects() });
				await queryClient.invalidateQueries({ queryKey: queryKeys.projectIndicators(id) });
				await queryClient.invalidateQueries({ queryKey: queryKeys.layers(id) });
				notice = m.maintenance_reset_done({ name });
			}
		});
	}

	function deleteProject() {
		const id = projectStore.id;
		const name = projectStore.config?.name || m.maintenance_this_project();
		if (!id) return;
		ask({
			title: m.maintenance_delete_confirm_title({ name }),
			description: m.maintenance_delete_confirm_description(),
			confirmLabel: m.maintenance_delete_confirm(),
			requireText: name,
			run: async () => {
				await deleteProjectAndReconcile(id, name, queryClient);
				// This route is scoped to a project that no longer exists. close() only
				// clears the store; the address has to move too, or the project layout
				// re-opens this id and open()'s 404 path seeds AND SAVES a draft —
				// resurrecting the row we just deleted. Toast, not `notice`: the page
				// unmounts.
				toast.success(m.maintenance_deleted({ name }));
				await goto('/');
			}
		});
	}

	async function checkIntegrity() {
		const id = projectStore.id;
		if (!id) return;
		pageError = null;
		integrityLoading = true;
		try {
			const { data, error } = await api.GET('/api/v1/projects/{project_id}/curated-integrity', {
				params: { path: { project_id: id } }
			});
			if (error) pageError = problemMessage(error, m.maintenance_integrity_failed());
			else integrity = data ?? null;
		} catch {
			// The server was not reached: the button must come back.
			pageError = m.maintenance_integrity_failed();
		} finally {
			integrityLoading = false;
		}
	}

	function repairIntegrity() {
		const id = projectStore.id;
		if (!id) return;
		ask({
			title: m.maintenance_repair_confirm_title(),
			description: m.maintenance_repair_confirm_description(),
			confirmLabel: m.maintenance_repair_confirm(),
			run: async () => {
				const { data, error } = await api.POST(
					'/api/v1/projects/{project_id}/curated-integrity/repair',
					{ params: { path: { project_id: id } } }
				);
				if (error) throw new Error(problemMessage(error, m.maintenance_repair_failed()));
				integrity = data ?? null;
				await queryClient.invalidateQueries({ queryKey: queryKeys.layers(id) });
				await queryClient.invalidateQueries({ queryKey: queryKeys.projectIndicators(id) });
				notice = m.maintenance_repaired();
			}
		});
	}
</script>

<svelte:head>
	<title>{m.maintenance_page_title()}</title>
</svelte:head>

<ConfigSection
	title={m.settings_section_maintenance()}
	description={m.maintenance_description()}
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
				<h2 class="text-md font-bold tracking-tight">{m.maintenance_integrity()}</h2>
				<Button
					variant="outline"
					size="sm"
					onclick={checkIntegrity}
					disabled={integrityLoading || !projectStore.id}
				>
					{#if integrityLoading}<Spinner class="size-4" aria-hidden="true" />{:else}<RefreshCw
							class="size-4"
						/>{/if}
					{m.maintenance_check()}
				</Button>
			</div>
			{#if !projectStore.id}
				<p class="text-muted-foreground text-sm">{m.maintenance_open_project_audit()}</p>
			{:else if integrity}
				<dl class="divide-border divide-y text-sm">
					<div class="flex items-center justify-between py-2">
						<dt class="text-muted-foreground">{m.maintenance_retired_observations()}</dt>
						<dd class="font-mono">{integrity.current_observations_on_retired_features}</dd>
					</div>
					<div class="flex items-center justify-between py-2">
						<dt class="text-muted-foreground">{m.maintenance_retired_relationships()}</dt>
						<dd class="font-mono">{integrity.current_relationships_with_retired_endpoints}</dd>
					</div>
				</dl>
				{#if coverageIssues.length > 0}
					<div class="space-y-1">
						<p class="text-sm font-medium">{m.maintenance_coverage_gaps()}</p>
						<p class="text-muted-foreground text-xs">
							{m.maintenance_coverage_hint()}
						</p>
						<ul class="text-muted-foreground list-disc pl-5 text-xs">
							{#each coverageIssues as c (c.type_slug + c.attribute_key)}
								<li>
									{m.maintenance_coverage_item({
										type: c.type_slug,
										attribute: c.attribute_key,
										missing: String(c.features_missing_current_value),
										total: String(c.current_features)
									})}
								</li>
							{/each}
						</ul>
					</div>
				{/if}
				{#if unreadable.length > 0}
					<div class="space-y-1">
						<p class="text-sm font-medium">{m.maintenance_unreadable_layers()}</p>
						<p class="text-muted-foreground text-xs">{m.maintenance_unreadable_layers_hint()}</p>
						<ul class="text-muted-foreground list-disc pl-5 text-xs">
							{#each unreadable as layer (layer.name)}
								<li>{layer.name}: {LAYER_PROBLEM[layer.problem]()}</li>
							{/each}
						</ul>
					</div>
				{/if}
				{#if repairableCount > 0}
					<Button variant="destructive" size="sm" onclick={repairIntegrity} disabled={busy}>
						<Trash2 class="size-4" />
						{m.maintenance_repair_rows({ count: repairableCount })}
					</Button>
				{:else}
					<p class="text-muted-foreground/70 text-xs italic">{m.maintenance_no_repairable()}</p>
				{/if}
			{:else}
				<p class="text-muted-foreground text-sm">
					{m.maintenance_run_check()}
				</p>
			{/if}
		</div>

		<!-- Destructive zone -->
		<div class="border-destructive/40 space-y-4 rounded-xl border p-6">
			<h2
				class="text-destructive text-md font-bold tracking-tight border-b border-destructive/30 pb-2"
			>
				{m.maintenance_danger_zone()}
			</h2>

			<!-- Current project -->
			<div class="flex items-start justify-between gap-4">
				<div class="space-y-1">
					<p class="text-sm font-medium">{m.maintenance_results_title()}</p>
					<p class="text-muted-foreground text-xs">
						{#if !projectStore.id}
							{m.maintenance_open_project_first()}
						{:else if !hasProjectResults}
							{m.maintenance_no_results()}
						{:else}
							{m.maintenance_results_hint({
								name: projectStore.config?.name || m.maintenance_this_project()
							})}
						{/if}
					</p>
				</div>
				<Button
					variant="destructive"
					size="sm"
					onclick={deleteProjectResults}
					disabled={busy || !projectStore.id || !hasProjectResults}
					aria-label={m.maintenance_results_title()}
				>
					<Trash2 class="size-4" />
				</Button>
			</div>
			<div class="flex items-start justify-between gap-4">
				<div class="space-y-1">
					<p class="text-sm font-medium">{m.maintenance_reset_title()}</p>
					<p class="text-muted-foreground text-xs">
						{#if !projectStore.id}
							{m.maintenance_open_project_reset()}
						{:else if !hasProjectData}
							{m.maintenance_nothing_built()}
						{:else}
							{m.maintenance_reset_hint({
								name: projectStore.config?.name || m.maintenance_this_project()
							})}
						{/if}
					</p>
				</div>
				<Button
					variant="destructive"
					size="sm"
					onclick={resetProject}
					disabled={busy || !projectStore.id || !hasProjectData}
					aria-label={m.maintenance_reset_title()}
				>
					<RotateCcw class="size-4" />
				</Button>
			</div>
			<div class="flex items-start justify-between gap-4">
				<div class="space-y-1">
					<p class="text-sm font-medium">{m.maintenance_delete_title()}</p>
					<p class="text-muted-foreground text-xs">
						{#if !projectStore.id}
							{m.maintenance_open_project_delete()}
						{:else}
							{m.maintenance_delete_hint({
								name: projectStore.config?.name || m.maintenance_this_project()
							})}
						{/if}
					</p>
				</div>
				<Button
					variant="destructive"
					size="sm"
					onclick={deleteProject}
					disabled={busy || !projectStore.id}
					aria-label={m.maintenance_delete_title()}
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
