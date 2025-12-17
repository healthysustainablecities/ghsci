<script lang="ts">
	import { getSettingsRaw, updateSettingsRaw } from '$lib/services/projects';
	import type { JSONSchema } from '$lib/services/settings';
	import { appState } from '$lib/state/app';
	import { notifications } from '$lib/stores/notifications.svelte';
	import type { components } from '$lib/types/api';
	import { type ProjectConfig } from '$lib/utils/projectConfig';
	import {
		getYamlSyntaxError,
		parseYaml,
		stringifyYaml,
		validateYamlConfig
	} from '$lib/utils/yamlUtils';
	import { onMount } from 'svelte';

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

	// Dynamically import YamlEditor to avoid SSR issues
	let YamlEditor: typeof import('$lib/components/YamlEditor.svelte').default | null = $state(null);

	let localYamlContent = $state<string>('');
	let originalYamlContent = $state<string | null>(null);
	let yamlError = $state<string | null>(null);
	let loadingYaml = $state(false);
	let saving = $state(false);
	let hasLoaded = $state(false);

	// ---------- Lifecycle ---------------------------------------------------

	onMount(async () => {
		// Load YamlEditor component
		const module = await import('$lib/components/YamlEditor.svelte');
		YamlEditor = module.default;

		// Load YAML content from API on mount - always fresh from ground truth
		await loadYamlContent();
		hasLoaded = true;
	});

	// ---------- Effects ----------------------------------------------------

	// Note: Initial YAML load happens in onMount to ensure it only runs once per component instance
	// We always load from API (ground truth), not from initialConfig prop

	// Validate YAML syntax in real-time
	$effect(() => {
		if (localYamlContent) {
			const syntaxError = getYamlSyntaxError(localYamlContent);
			if (syntaxError) {
				yamlError = syntaxError.message;
			} else if (yamlError && yamlError.startsWith('Line')) {
				// Clear syntax error, but keep validation errors until save
				yamlError = null;
			}
		}
	});

	// ---------- Methods ----------------------------------------------------

	export function hasUnsavedChanges(): boolean {
		if (originalYamlContent === null) return false;
		return localYamlContent !== originalYamlContent;
	}

	export async function save(): Promise<void> {
		await handleSave();
	}

	export async function reload(): Promise<void> {
		hasLoaded = false;
		await loadYamlContent();
		hasLoaded = true;
	}

	// ---------- Helper Functions -------------------------------------------

	async function loadYamlContent(): Promise<void> {
		yamlError = null;
		loadingYaml = true;
		try {
			const result = await getSettingsRaw();
			if (result.error) {
				notifications.error('Failed to load YAML', result.error);
				// Fallback to stringifying current config
				const yamlString = stringifyYaml(initialConfig);
				localYamlContent = yamlString;
				originalYamlContent = yamlString;
			} else if (result.data?.content) {
				localYamlContent = result.data.content;
				originalYamlContent = result.data.content;
			} else {
				// Fallback to stringifying current config
				const yamlString = stringifyYaml(initialConfig);
				localYamlContent = yamlString;
				originalYamlContent = yamlString;
			}
		} catch (error) {
			notifications.error(
				'Failed to load YAML',
				error instanceof Error ? error.message : 'Unknown error'
			);
			// Fallback to stringifying current config
			const yamlString = stringifyYaml(initialConfig);
			localYamlContent = yamlString;
			originalYamlContent = yamlString;
		} finally {
			loadingYaml = false;
		}
	}

	// ---------- Handlers ---------------------------------------------------

	async function handleSave(): Promise<void> {
		if (saving) return;

		// YAML mode
		if (yamlError) {
			notifications.error('Cannot save', 'Please fix YAML errors before saving');
			return;
		}

		// Validate YAML
		const validation = validateYamlConfig(localYamlContent, schema);
		if (!validation.valid) {
			const errorMsg = validation.errors?.join('\n') || 'Validation failed';
			yamlError = errorMsg;
			notifications.error('YAML validation failed', errorMsg);
			return;
		}

		saving = true;
		try {
			// Log what we're sending to the API
			const payload = { content: localYamlContent };
			console.log('📤 Sending to API:', payload);
			console.log('📄 YAML Content:', localYamlContent);

			const result = await updateSettingsRaw(localYamlContent);

			if (result.error) {
				notifications.error('Failed to update settings', result.error);
				return;
			}

			notifications.success('Settings updated', 'Settings have been saved successfully');

			// Update original state
			originalYamlContent = localYamlContent;
			yamlError = null;

			// Update global state - parse YAML and update
			const parsed = parseYaml(localYamlContent);
			if (parsed) {
				const updatedSettings: SettingsResponse = { config: parsed as Record<string, unknown> };
				appState.updateSettings(updatedSettings);
			}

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

<div class="yaml-view">
	{#if loadingYaml || !YamlEditor}
		<p>Loading YAML...</p>
	{:else}
		<YamlEditor bind:value={localYamlContent} height="500px" />
		{#if yamlError}
			<div class="yaml-error">
				<p class="error-message">YAML Error: {yamlError}</p>
			</div>
		{/if}
	{/if}
</div>

<style>
	.yaml-view {
		display: flex;
		flex-direction: column;
		gap: 1rem;
	}

	.yaml-error {
		margin-top: 1rem;
		padding: 1rem;
		background-color: var(--cds-support-error-inverse, #fff1f1);
		border: 1px solid var(--cds-support-error, #da1e28);
		border-radius: 4px;
	}

	.error-message {
		color: var(--cds-support-error, #da1e28);
		margin: 0;
	}
</style>
