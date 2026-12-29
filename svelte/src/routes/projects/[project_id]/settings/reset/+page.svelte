<script lang="ts">
	import { goto } from '$app/navigation';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { toast } from 'svelte-sonner';
	import { invalidateAfterPhase } from '#lib/api/afterPhase.svelte.js';
	import { api } from '#lib/api/client.js';
	import { projectIndicatorsQuery } from '#lib/api/indicators.js';
	import { layersManifestQuery } from '#lib/api/layers.js';
	import { deleteProjectAndReconcile } from '#lib/api/projectActions.js';
	import { configSchemaQuery } from '#lib/api/queries.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import { problemMessage } from '#lib/api/submit.js';
	import SettingsGroup from '#lib/components/settings/SettingsGroup.svelte';
	import SettingsPage from '#lib/components/settings/SettingsPage.svelte';
	import { ActionRow } from '#lib/components/ui/action-row/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import ConfirmedActionDialog from '#lib/components/ui/confirm-dialog/ConfirmedActionDialog.svelte';
	import {
		ConfirmedAction,
		type ConfirmableAction
	} from '#lib/components/ui/confirm-dialog/confirmedAction.svelte.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { changedSettings, restoreDefaults } from '#lib/settings/draft.svelte.js';
	import { settingOf } from '#lib/settings/registry.js';
	import type { JsonSchema } from '#lib/settings/schema.js';
	import { projectStore } from '#lib/stores/project.svelte.js';

	const queryClient = useQueryClient();
	const action = new ConfirmedAction();

	// Each button is off when there is nothing for it to act on.
	const manifest = layersManifestQuery(() => projectStore.id);
	const indicators = projectIndicatorsQuery(() => projectStore.id);
	const configSchema = configSchemaQuery();
	const schema = $derived(configSchema.data as JsonSchema | undefined);
	const hasData = $derived(manifest.data?.has_data ?? false);
	const hasResults = $derived(indicators.data?.items.some((item) => item.computed) ?? false);
	const changed = $derived(schema ? changedSettings(projectStore.config, schema) : []);
	const name = $derived(projectStore.config.name || m.maintenance_this_project());

	function restore(): ConfirmableAction {
		return {
			title: m.reset_defaults_confirm_title(),
			description: m.reset_defaults_confirm_description({
				settings: changed.map((id) => settingOf(id).label()).join(', ')
			}),
			confirmLabel: m.reset_defaults(),
			run: async () => {
				restoreDefaults(projectStore.config, schema!);
				action.notice = m.reset_defaults_done();
			}
		};
	}

	function deleteResults(): ConfirmableAction {
		const id = projectStore.id;
		return {
			title: m.reset_results_confirm_title({ name }),
			description: m.reset_results_hint(),
			confirmLabel: m.reset_results(),
			run: async () => {
				const { error } = await api.DELETE('/api/v1/projects/{project_id}/indicator-results', {
					params: { path: { project_id: id } }
				});
				if (error) throw new Error(problemMessage(error, m.maintenance_results_failed()));
				await queryClient.invalidateQueries({ queryKey: queryKeys.projectIndicators(id) });
				await queryClient.invalidateQueries({ queryKey: queryKeys.layers(id) });
				action.notice = m.reset_results_done();
			}
		};
	}

	function deleteData(): ConfirmableAction {
		const id = projectStore.id;
		return {
			title: m.reset_data_confirm_title({ name }),
			description: m.reset_data_hint(),
			confirmLabel: m.reset_data(),
			requireText: name,
			run: async () => {
				const { error } = await api.POST('/api/v1/projects/{project_id}/reset', {
					params: { path: { project_id: id } }
				});
				if (error) throw new Error(problemMessage(error, m.maintenance_reset_failed()));
				await queryClient.invalidateQueries({ queryKey: queryKeys.projects() });
				await invalidateAfterPhase(queryClient, id);
				action.notice = m.reset_data_done();
			}
		};
	}

	function deleteProject(): ConfirmableAction {
		const id = projectStore.id;
		return {
			title: m.maintenance_delete_confirm_title({ name }),
			description: m.reset_project_hint(),
			confirmLabel: m.maintenance_delete_confirm(),
			requireText: name,
			run: async () => {
				await deleteProjectAndReconcile(id, name, queryClient);
				// This address is of a project that no longer exists: staying would open it
				// again and save an empty one in its place. A toast, as the page goes.
				toast.success(m.maintenance_deleted({ name }));
				await goto('/');
			}
		};
	}
</script>

{#snippet row(
	title: string,
	description: string,
	ask: () => ConfirmableAction,
	nothing: string | null = null,
	variant: 'outline' | 'destructive' = 'destructive'
)}
	<ActionRow {title} {description} note={nothing ?? undefined}>
		<Button
			{variant}
			size="sm"
			aria-label={title}
			disabled={action.busy || nothing !== null}
			onclick={() => action.ask(ask())}
		>
			{variant === 'outline' ? m.reset_button_restore() : m.confirm_delete()}
		</Button>
	</ActionRow>
{/snippet}

<SettingsPage page="reset">
	{#if action.error}<InlineMessage variant="error" title={action.error} />{/if}
	{#if action.notice}<InlineMessage variant="success" title={action.notice} />{/if}
	<SettingsGroup>
		{@render row(
			m.reset_defaults(),
			m.reset_defaults_hint(),
			restore,
			changed.length ? null : m.reset_defaults_none(),
			'outline'
		)}
	</SettingsGroup>
	<SettingsGroup>
		{@render row(
			m.reset_results(),
			m.reset_results_hint(),
			deleteResults,
			hasResults ? null : m.maintenance_no_results()
		)}
		{@render row(
			m.reset_data(),
			m.reset_data_hint(),
			deleteData,
			hasData ? null : m.reset_data_none()
		)}
		{@render row(m.maintenance_delete_confirm(), m.reset_project_hint(), deleteProject)}
	</SettingsGroup>
</SettingsPage>

<ConfirmedActionDialog {action} />
