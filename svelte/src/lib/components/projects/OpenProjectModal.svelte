<script lang="ts">
	import { goto } from '$app/navigation';
	import { Modal } from 'carbon-components-svelte';
	import ProjectGrid from './ProjectGrid.svelte';

	let { open = $bindable(false), onclose } = $props<{
		open?: boolean;
		onclose?: () => void;
	}>();

	async function handleProjectOpen(name: string) {
		onclose?.();
		await goto('/results');
	}
</script>

<Modal
	preventCloseOnClickOutside
	bind:open
	modalHeading="Open Project"
	secondaryButtonText="Cancel"
	passiveModal
	on:close={onclose}
>
	<ProjectGrid onopen={handleProjectOpen} />
</Modal>
