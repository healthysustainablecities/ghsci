<script lang="ts">
	import SettingsForm from '$lib/components/settings/SettingsForm.svelte';
	import { updateProjectSettings } from '$lib/services/projects';
	import type { JSONSchema } from '$lib/services/settings';
	import { appState } from '$lib/state/app';
	import { notifications } from '$lib/stores/notifications.svelte';
	import type { components } from '$lib/types/api';
	import { getCurrentConfig, normalizeConfig, type ProjectConfig } from '$lib/utils/projectConfig';
	import { deepEqual } from '$lib/utils/yamlUtils';
	import { Button } from 'carbon-components-svelte';

	// ---------- Types -------------------------------------------------------

	type SettingsResponse = components['schemas']['SettingsResponse'];

	// ---------- Props -------------------------------------------------------

	let {
		schema,
		initialConfig,
		onsaved
	}: {
		schema: JSONSchema;
		initialConfig: ProjectConfig;
		onsaved?: () => void;
	} = $props();

	// ---------- State ------------------------------------------------------

	let localFormState = $state<ProjectConfig>({ ...initialConfig });
	let originalFormState = $state<ProjectConfig>({ ...initialConfig });
	let saving = $state(false);

	// ---------- Effects ----------------------------------------------------

	// Sync localFormState when initialConfig prop changes
	$effect(() => {
		const freshConfig = normalizeConfig(initialConfig);
		localFormState = { ...freshConfig };
		originalFormState = { ...freshConfig };
	});

	// ---------- Methods ----------------------------------------------------

	export function hasUnsavedChanges(): boolean {
		return !deepEqual(localFormState, originalFormState);
	}

	export async function save(): Promise<void> {
		await handleSave();
	}

	// ---------- Handlers ---------------------------------------------------

	function handleFormChange(newConfig: ProjectConfig): void {
		localFormState = { ...newConfig };
	}

	async function handleSave(): Promise<void> {
		if (saving) return;

		saving = true;
		try {
			const config = getCurrentConfig(localFormState);
			const result = await updateProjectSettings(config);

			if (result.error) {
				notifications.error('Failed to update settings', result.error);
				return;
			}

			notifications.success('Settings updated', 'Settings have been saved successfully');

			// Update original state
			originalFormState = { ...localFormState };

			// Update global state
			const updatedSettings: SettingsResponse = { config };
			appState.updateSettings(updatedSettings);

			// Notify parent
			onsaved?.();
		} catch (error) {
			let errorMessage = 'Unknown error occurred';
			if (error instanceof Error) {
				errorMessage = error.message;
			} else if (error && typeof error === 'object') {
				const e = error as { detail?: string; message?: string };
				errorMessage = e.detail || e.message || errorMessage;
			}
			notifications.error('Failed to update settings', errorMessage);
		} finally {
			saving = false;
		}
	}
</script>

<SettingsForm bind:config={localFormState} {schema} onchange={handleFormChange} />

<div class="settings-actions">
	<Button kind="primary" onclick={handleSave} disabled={saving}>
		{saving ? 'Saving...' : 'Save Settings'}
	</Button>
</div>

<style>
	.settings-actions {
		display: flex;
		align-items: center;
		gap: 1rem;
		margin-top: 2rem;
		padding-top: 1.5rem;
		border-top: 1px solid var(--cds-border-subtle-01);
	}
</style>
