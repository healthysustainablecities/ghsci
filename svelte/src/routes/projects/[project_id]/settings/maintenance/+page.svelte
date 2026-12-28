<script lang="ts">
	import { goto } from '$app/navigation';
	import { invalidateAfterPhase } from '#lib/api/afterPhase.svelte.js';
	import { api } from '#lib/api/client.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import { deleteProjectAndReconcile } from '#lib/api/projectActions.js';
	import { projectIndicatorsQuery } from '#lib/api/indicators.js';
	import { layersManifestQuery } from '#lib/api/layers.js';
	import type { components } from '#lib/api/schema.js';
	import { problemMessage } from '#lib/api/submit.js';
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Card } from '#lib/components/ui/card/index.js';
	import ConfirmedActionDialog from '#lib/components/ui/confirm-dialog/ConfirmedActionDialog.svelte';
	import { ConfirmedAction } from '#lib/components/ui/confirm-dialog/confirmedAction.svelte.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import ActionRow from '#lib/components/settings/ActionRow.svelte';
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

	const action = new ConfirmedAction();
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

	const name = $derived(projectStore.config?.name || m.maintenance_this_project());
	const resultsHint = $derived.by(() => {
		if (!projectStore.id) return m.maintenance_open_project_first();
		return hasProjectResults ? m.maintenance_results_hint({ name }) : m.maintenance_no_results();
	});
	const resetHint = $derived.by(() => {
		if (!projectStore.id) return m.maintenance_open_project_reset();
		return hasProjectData ? m.maintenance_reset_hint({ name }) : m.maintenance_nothing_built();
	});
	const deleteHint = $derived(
		projectStore.id ? m.maintenance_delete_hint({ name }) : m.maintenance_open_project_delete()
	);

	function deleteProjectResults() {
		const id = projectStore.id;
		if (!id) return;
		action.ask({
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
				action.notice = m.maintenance_results_deleted({ name });
			}
		});
	}

	function resetProject() {
		const id = projectStore.id;
		if (!id) return;
		action.ask({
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
				await invalidateAfterPhase(queryClient, id);
				action.notice = m.maintenance_reset_done({ name });
			}
		});
	}

	function deleteProject() {
		const id = projectStore.id;
		if (!id) return;
		action.ask({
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
		action.error = null;
		integrityLoading = true;
		try {
			const { data, error } = await api.GET('/api/v1/projects/{project_id}/curated-integrity', {
				params: { path: { project_id: id } }
			});
			if (error) action.error = problemMessage(error, m.maintenance_integrity_failed());
			else integrity = data ?? null;
		} catch {
			// The server was not reached: the button must come back.
			action.error = m.maintenance_integrity_failed();
		} finally {
			integrityLoading = false;
		}
	}

	function repairIntegrity() {
		const id = projectStore.id;
		if (!id) return;
		action.ask({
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
				action.notice = m.maintenance_repaired();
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
	error={action.error}
>
	<div class="space-y-6 max-w-2xl">
		{#if action.notice}
			<InlineMessage variant="success" title={action.notice} />
		{/if}

		<!-- Curated integrity -->
		<Card as="div">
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
					<Button variant="destructive" size="sm" onclick={repairIntegrity} disabled={action.busy}>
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
		</Card>

		<!-- Destructive zone -->
		<div class="border-destructive/40 space-y-4 rounded-xl border p-6">
			<h2
				class="text-destructive text-md font-bold tracking-tight border-b border-destructive/30 pb-2"
			>
				{m.maintenance_danger_zone()}
			</h2>

			<ActionRow title={m.maintenance_results_title()} description={resultsHint}>
				<Button
					variant="destructive"
					size="sm"
					onclick={deleteProjectResults}
					disabled={action.busy || !projectStore.id || !hasProjectResults}
					aria-label={m.maintenance_results_title()}
				>
					<Trash2 class="size-4" />
				</Button>
			</ActionRow>
			<ActionRow title={m.maintenance_reset_title()} description={resetHint}>
				<Button
					variant="destructive"
					size="sm"
					onclick={resetProject}
					disabled={action.busy || !projectStore.id || !hasProjectData}
					aria-label={m.maintenance_reset_title()}
				>
					<RotateCcw class="size-4" />
				</Button>
			</ActionRow>
			<ActionRow title={m.maintenance_delete_title()} description={deleteHint}>
				<Button
					variant="destructive"
					size="sm"
					onclick={deleteProject}
					disabled={action.busy || !projectStore.id}
					aria-label={m.maintenance_delete_title()}
				>
					<Trash2 class="size-4" />
				</Button>
			</ActionRow>
		</div>
	</div>
</ConfigSection>

<ConfirmedActionDialog {action} />
