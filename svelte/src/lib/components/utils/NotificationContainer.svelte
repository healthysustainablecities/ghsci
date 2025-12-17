<script lang="ts">
	import { notifications } from '$lib/stores/notifications.svelte';
	import { ToastNotification } from 'carbon-components-svelte';
	import { fly } from 'svelte/transition';
</script>

<div class="notification-container">
	{#each notifications.items as notification (notification.id)}
		<div class="notification-wrapper" transition:fly={{ x: 0, duration: 300 }}>
			<ToastNotification
				title={notification.title}
				subtitle={notification.subtitle}
				caption={notification.caption}
				kind={notification.kind}
				lowContrast={notification.lowContrast}
				timeout={0}
				hideCloseButton={false}
				on:close={() => notifications.remove(notification.id)}
			/>
		</div>
	{/each}
</div>

<style>
	.notification-container {
		position: fixed;
		bottom: 3rem;
		left: 1rem;
		z-index: 9000;
		display: flex;
		flex-direction: column;
		gap: 0.5rem;
		pointer-events: none;
		padding: 0;
		margin: 0;
	}

	.notification-wrapper {
		pointer-events: auto;
	}

	.notification-container :global(.bx--toast-notification) {
		margin-bottom: 0;
		width: auto;
		max-width: 90vw;
	}
</style>
