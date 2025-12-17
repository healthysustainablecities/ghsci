<script lang="ts">
	import { SettingsFormView, SettingsYamlView } from '$lib/components/settings';
	import { appState } from '$lib/state/app';
	import type { components } from '$lib/types/api';
	import { normalizeConfig, type ProjectConfig } from '$lib/utils/projectConfig';
	import { Button, Column, Grid, Modal, Row } from 'carbon-components-svelte';

	// ---------- Types -------------------------------------------------------

	interface PageData {
		settings: {
			data: components['schemas']['SettingsResponse'] | null;
			error: string | null;
		};
	}

	// ---------- Props -------------------------------------------------------

	const { data } = $props<{ data: PageData }>();

	// ---------- State -------------------------------------------------------

	let currentConfig = $state<ProjectConfig>(normalizeConfig(data.settings.data?.config ?? {}));
	let showYamlModal = $state(false);
	let yamlModalKey = $state(0);
	let yamlViewRef = $state<SettingsYamlView | null>(null);
	let formViewRef = $state<SettingsFormView | null>(null);

	// ---------- Effects -----------------------------------------------------

	$effect(() => {
		if (data.settings.data) {
			appState.updateSettings(data.settings.data);
		}
	});

	$effect(() => {
		const unsubscribe = appState.subscribe((state) => {
			if (state.settings?.config) {
				const newConfig = normalizeConfig(state.settings.config);
				if (JSON.stringify(newConfig) !== JSON.stringify(currentConfig)) {
					currentConfig = newConfig;
				}
			}
		});
		return unsubscribe;
	});

	// ---------- Handlers ----------------------------------------------------

	function handleOpenYamlEditor() {
		// Increment key to force component remount and reload from API
		yamlModalKey++;
		showYamlModal = true;
	}

	async function handleSave() {
		console.log('handleSave');
		// Log global state before saving
		type AppState = {
			activeProject: string | null;
			settings: components['schemas']['SettingsResponse'] | null;
			loading: boolean;
			error: string | null;
		};
		let currentState: AppState | null = null;
		const unsubscribe = appState.subscribe((state: AppState) => {
			currentState = state;
		});
		unsubscribe();
		console.log('🌍 Global State (before save):', JSON.stringify(currentState, null, 2));

		await yamlViewRef?.save();
		showYamlModal = false;
	}

	function handleCancel() {
		showYamlModal = false;
	}
</script>

<div class="settings-page" style="background-color: var(--cds-background);">
	<Grid>
		<Row>
			<Column>
				<div class="header-row">
					<h1>Settings</h1>
					<Button kind="tertiary" onclick={handleOpenYamlEditor}>Edit YAML</Button>
				</div>
				{#if data.settings.error}
					<p class="error-message">
						Failed to load settings: {data.settings.error}
					</p>
				{/if}
			</Column>
		</Row>
	</Grid>

	<SettingsFormView bind:this={formViewRef} schema={data.schema} initialConfig={currentConfig} />
</div>

<!-- Full Screen YAML Editor Modal -->
{#if showYamlModal}
	<Modal
		bind:open={showYamlModal}
		modalHeading="YAML Editor"
		primaryButtonText="Save"
		secondaryButtonText="Cancel"
		on:submit={handleSave}
		on:click:button--secondary={handleCancel}
		on:close={handleCancel}
		size="lg"
		class="yaml-modal"
	>
		<SettingsYamlView
			key={yamlModalKey}
			bind:this={yamlViewRef}
			schema={data.schema}
			initialConfig={currentConfig}
		/>
	</Modal>
{/if}

<style>
	.settings-page {
		width: 100%;
		min-height: 100vh;
		padding-bottom: 2rem;
	}

	.header-row {
		display: flex;
		justify-content: space-between;
		align-items: center;
		margin-bottom: 2rem;
	}

	.error-message {
		color: var(--cds-support-error, #da1e28);
		margin-bottom: 1rem;
		padding: 0.75rem;
		border-radius: 4px;
	}
</style>
