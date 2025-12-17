<script lang="ts">
	import { browser } from '$app/environment';
	import { NewProjectWizard, OpenProjectModal } from '$lib/components/projects';
	import { appState } from '$lib/state/app';
	import 'carbon-components-svelte/css/g100.css';
	import { onMount } from 'svelte';
	import '../app.css';


	import {
		Column,
		Content,
		Grid,
		Header,
		HeaderAction,
		HeaderActionLink,
		HeaderPanelDivider,
		HeaderPanelLink,
		HeaderPanelLinks,
		HeaderUtilities,
		OverflowMenu,
		OverflowMenuItem,
		Row,
		SkipToContent
	} from 'carbon-components-svelte';

	import { page } from '$app/state';
	import NotificationContainer from '$lib/components/utils/NotificationContainer.svelte';
	import { UserAvatarFilledAlt } from 'carbon-icons-svelte';
	import IbmSecureInfrastructureOnVpcForRegulatedIndustries from 'carbon-icons-svelte/lib/IbmSecureInfrastructureOnVpcForRegulatedIndustries.svelte';
	import Map from 'carbon-icons-svelte/lib/Map.svelte';
	import Settings from 'carbon-icons-svelte/lib/Settings.svelte';

	let isOpen1 = $state(false);
	let isOpen2 = $state(false);
	let isOpen3 = $state(false);
	let openProjectModalOpen = $state(false);
	let newProjectWizardOpen = $state(false);

	const { data, children } = $props<{ data: import('./$types').LayoutData; children: any }>();

	function isActive(path: string): boolean {
		return page.url.pathname === path;
	}

	onMount(() => {
		document.documentElement.setAttribute('data-carbon-theme', 'g100');
	});

	$effect(() => {
		if (!browser) return;

		appState.initFromSSR({
			activeProject: data.activeProject ?? null,
			settings: data.settings ?? null,
			schema: data.schema ?? null,
			regionBounds: data.regionBounds ?? null
		});
	});

	let currentProject = $state<string | null>(null);

	$effect(() => {
		const unsubscribe = appState.subscribe((s) => {
			currentProject = s.activeProject;
		});

		return () => unsubscribe();
	});

	$effect(() => {
		if (data.schema) {
			appState.updateSchema(data.schema);
		}
	});
</script>

<NotificationContainer />

<Header company="GHSCI" platformName="GHSCI">
	<svelte:fragment slot="skip-to-content">
		<SkipToContent />
	</svelte:fragment>

	<HeaderUtilities>
		<div
			class="project-chip"
			role="group"
			aria-label={`Project ${currentProject ?? 'no project'} actions`}
		>
			<span style="font-weight:bold;">{currentProject ?? 'no project'}</span>
			<OverflowMenu>
				<OverflowMenuItem
					text="New Project..."
					on:click={() => {
						newProjectWizardOpen = true;
					}}
				/>
				<OverflowMenuItem
					text="Open Project..."
					on:click={() => {
						openProjectModalOpen = true;
					}}
				/>
				<OverflowMenuItem
					hasDivider
					text="Close"
                    disabled={!$appState.activeProject}
					on:click={() => {
						appState.close();
					}}
				/>
			</OverflowMenu>
			<span class="hdr-sep" role="separator" aria-orientation="vertical"></span>
		</div>

		{#if $appState.activeProject}
			<HeaderActionLink href="/results">
				<svelte:fragment slot="icon">
					<IbmSecureInfrastructureOnVpcForRegulatedIndustries />
				</svelte:fragment>
			</HeaderActionLink>
			<HeaderActionLink href="/map">
				<svelte:fragment slot="icon">
					<Map />
				</svelte:fragment>
			</HeaderActionLink>
			<HeaderActionLink href="/settings">
				<svelte:fragment slot="icon">
					<Settings />
				</svelte:fragment>
			</HeaderActionLink>
		{/if}

		<span class="hdr-sep" role="separator" aria-orientation="vertical"></span>

		<!-- <HeaderAction
            bind:isOpen={isOpen1}
            on:open={() => {
              isOpen2 = false;
              isOpen3 = false;
            }}
          >
            <svelte:fragment slot="icon">
              <SettingsAdjust size={20} />
            </svelte:fragment>
            <HeaderPanelLinks>
              <HeaderPanelDivider>Switcher subject 1</HeaderPanelDivider>
              <HeaderPanelLink>Switcher item 1</HeaderPanelLink>
              <HeaderPanelDivider>Switcher subject 2</HeaderPanelDivider>
              <HeaderPanelLink>Switcher item 1</HeaderPanelLink>
            </HeaderPanelLinks>
          </HeaderAction>  -->

		<HeaderAction
            bind:isOpen={isOpen2}
            on:open={() => {
              isOpen1 = false;
              isOpen3 = false;
            }}
          >
            <svelte:fragment slot="icon">
              <UserAvatarFilledAlt size={20} />
            </svelte:fragment>
            <HeaderPanelLinks>
              <HeaderPanelDivider>Switcher subject 1</HeaderPanelDivider>
              <HeaderPanelLink>Switcher item 1</HeaderPanelLink>
              <HeaderPanelDivider>Switcher subject 2</HeaderPanelDivider>
              <HeaderPanelLink>Switcher item 1</HeaderPanelLink>
            </HeaderPanelLinks>
          </HeaderAction>

		<HeaderAction
            bind:isOpen={isOpen3}
            on:open={() => {
              isOpen1 = false;
              isOpen2 = false;
            }}
          >
            <HeaderPanelLinks>
              <HeaderPanelDivider>Switcher subject 1</HeaderPanelDivider>
              <HeaderPanelLink>Switcher item 1</HeaderPanelLink>
            </HeaderPanelLinks>
          </HeaderAction>
	</HeaderUtilities>
</Header>

<Content>
	<Grid>
		<Row>
			<Column>
				{@render children()}
			</Column>
		</Row>
	</Grid>
</Content>

<OpenProjectModal
	bind:open={openProjectModalOpen}
	onclose={() => {
		openProjectModalOpen = false;
	}}
/>

<NewProjectWizard
	bind:open={newProjectWizardOpen}
	onclose={() => {
		newProjectWizardOpen = false;
	}}
/>

<style>
	.project-chip {
		display: inline-flex;
		align-items: center;
		gap: 0.25rem;
		vertical-align: middle;
	}
	.hdr-sep {
		width: 1px;
		align-self: stretch; /* full header height */
		background: var(--cds-border-inverse);
		opacity: 0.5; /* subtle contrast on dark bars */
		margin: 0.75rem 0.5rem;
	}
</style>
