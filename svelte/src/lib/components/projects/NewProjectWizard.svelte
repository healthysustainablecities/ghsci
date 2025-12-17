<script lang="ts">
	import { goto } from '$app/navigation';
	import {
		createProject,
		listProjects
	} from '$lib/services/projects';
	import { appState } from '$lib/state/app';
	import { notifications } from '$lib/stores/notifications.svelte';
	import type { ProjectConfig } from '$lib/utils/projectConfig';
	import {
		InlineLoading,
		Modal,
		ProgressIndicator,
		ProgressStep,
		TextInput
	} from 'carbon-components-svelte';
	import RegionSelector, { type RegionData } from '../region/RegionSelector.svelte';
	import OSMDataSettings, { type OSMData } from '../settings/OSMDataSettings.svelte';
	import POISDataSettings, { type POISData } from '../settings/POISDataSettings.svelte';
	import PopulationDataSettings, { type PopulationData } from '../settings/PopulationDataSettings.svelte';


	const steps = [
		'Project name',
		'Study region',
		'OSM data',
		'Population data',
		'POIS data',
		'Review'
	];

    let activeStep = $state(0);
	let projectName = $state('');
	let description = $state('');
	let {open = $bindable(false), onclose }: { open?: boolean; onclose?: () => void } = $props();
    let creating = $state(false);
    let config = $state<ProjectConfig>({});
	let errors = $state<string[]>([]);

    const canProceed = $derived(canProceedToNext());

    $effect(() => {
        if ($appState.schemaHelper) {
            config = $appState.schemaHelper.getDefaultConfig() ?? {};
        }
    });

    $effect(() => {
        if (open) {
            // Reset form to step 0 and default config when wizard opens
            activeStep = 0;
            projectName = '';
            description = '';
            config = $appState.schemaHelper?.getDefaultConfig() ?? {};
            errors = [];
            creating = false;
        }
    });


	// Validate project name
	function validateProjectName(name: string): string | null {
		if (!name || name.trim().length === 0) {
			return 'Project name is required';
		}
		// Alphanumeric, dash, underscore, dot
		if (!/^[a-z0-9._-]+$/.test(name)) {
			return 'Use lowercase letters, numbers, and hyphens only';
		}
		return null;
	}

	async function checkProjectNameExists(name: string): Promise<boolean> {
		try {
			const { data: projects } = await listProjects();
			if (!projects) return false;
			return projects.some((p) => p.name.toLowerCase() === name.toLowerCase());
		} catch {
			return false; // Fail open - don't block user if check fails
		}
	}

    function canProceedToNext(): boolean {
		switch (activeStep) {
			case 0:
            return validateProjectName(projectName) === null;
			case 1:
				return config.region !== undefined;
			case 2:
				return config.osm !== undefined;
			case 3:
				return config.population !== undefined;
			case 4:
				return config.pois !== undefined;
            case 5:
            return config.region !== undefined &&
                   config.osm !== undefined &&
                   config.population !== undefined &&
                   config.pois !== undefined;
			default:
				return false;
		}
	}

	async function handleNext() {
		if (activeStep === 0) {
			const exists = await checkProjectNameExists(projectName);
			if (exists) {
				errors = ['Project name already exists'];
				return;
			}
		}
		activeStep = Math.min(activeStep + 1, steps.length - 1);
	}

	function handleBack() {
		activeStep = Math.max(activeStep - 1, 0);
	}


	async function handleCreate() {
		creating = true;
		errors = [];

		try {
			const payload = {
				name: projectName,
				description: description || projectName,
				config: config as Record<string, unknown>
			};
			const { data, error } = await createProject(payload);


            console.log('data', data);
            console.log('error', error);

			if (error) {
				errors = [error];
				notifications.error('Failed to create project', error);
				return;
			}

			// Success - select the newly created project automatically and navigate to results
			notifications.success('Project created', `Project "${projectName}" has been created successfully`);
			await appState.select(projectName);
            await goto('/results');
			open = false;
			onclose?.();

		} catch (e) {
			const errorMessage = e instanceof Error ? e.message : 'Failed to create project';
			errors = [errorMessage];
			notifications.error('Project creation failed', errorMessage);
		} finally {
			creating = false;
		}
	}

	function handleCancel() {
		open = false;
		onclose?.();
	}

    function handleRegionChange(newValue: RegionData | undefined): void {
        console.log('handleRegionChange', newValue);
		config = { ...config, region: newValue };
	}
	function handleOSMChange(newValue: OSMData | undefined): void {
		console.log('handleOSMChange', newValue);
		config = { ...config, osm: newValue };
	}
	function handlePopulationChange(newValue: PopulationData | undefined): void {
		console.log('handlePopulationChange', newValue);
		config = { ...config, population: newValue };
	}
	function handlePOISChange(newValue: POISData | undefined): void {
		console.log('handlePOISChange', newValue);
		config = { ...config, pois: newValue };
	}


</script>

<Modal
	bind:open
    preventCloseOnClickOutside
	modalHeading="Create New Project"
	primaryButtonText={activeStep === steps.length - 1
		? creating
			? 'Creating…'
			: 'Create Project'
		: 'Next'}
	secondaryButtonText={activeStep === 0 ? 'Cancel' : 'Back'}
	primaryButtonDisabled={!canProceed || creating}
	on:click:button--secondary={activeStep === 0 ? handleCancel : handleBack}
	on:submit={activeStep === steps.length - 1 ? handleCreate : handleNext}
	size="lg"
>
	{#if creating}
		<div style="padding: 2rem; text-align: center;">
			<InlineLoading description="Creating project..." />
		</div>
	{:else}
		<div class="progress-wrapper">
			<ProgressIndicator vertical={false} spaceEqually>
				<ProgressStep complete={0 < activeStep} current={0 === activeStep} label={steps[0]} />
				<ProgressStep complete={1 < activeStep} current={1 === activeStep} label={steps[1]} />
				<ProgressStep complete={2 < activeStep} current={2 === activeStep} label={steps[2]} />
				<ProgressStep complete={3 < activeStep} current={3 === activeStep} label={steps[3]} />
				<ProgressStep complete={4 < activeStep} current={4 === activeStep} label={steps[4]} />
				<ProgressStep complete={5 < activeStep} current={5 === activeStep} label={steps[5]} />
			</ProgressIndicator>
		</div>

		<div class="wizard-content">
			{#if activeStep === 0}
				<div class="step-content">
					<TextInput
						labelText="Project name"
                        invalid={errors.length > 0}
                        invalidText={errors[0]}
						bind:value={projectName}
						on:input={() => {}}
						placeholder="e.g., my-project"
					/>

					<TextInput
						labelText="Description"
						bind:value={description}
						placeholder="Optional project description"
					/>
				</div>
			{:else if activeStep === 1}
				<div class="step-content">
                    <RegionSelector value={config.region} onchange={handleRegionChange} />
				</div>
			{:else if activeStep === 2}
				<div class="step-content">
					<OSMDataSettings value={config.osm} onchange={handleOSMChange} />
				</div>
			{:else if activeStep === 3}
				<div class="step-content">
					<PopulationDataSettings value={config.population} onchange={handlePopulationChange} />
				</div>
			{:else if activeStep === 4}
				<div class="step-content">
                    <POISDataSettings value={config.pois} onchange={handlePOISChange} />
				</div>
			{:else if activeStep === 5}
				<div class="step-content">
					<div>region:</div>
					<div>{JSON.stringify(config.region)}</div>
					<div>osm:</div>
					<div>{JSON.stringify(config.osm)}</div>
					<div>population:</div>
					<div>{JSON.stringify(config.population)}</div>
					<div>pois:</div>
					<div>{JSON.stringify(config.pois)}</div>

				</div>
			{/if}
		</div>
	{/if}
</Modal>

<style>
	.progress-wrapper :global(.bx--progress) {
		padding: 1rem;
	}

	.wizard-content {
		margin-top: 0.5rem;
	}

	.step-content {
		display: flex;
		flex-direction: column;
		gap: 1rem;
	}
</style>
