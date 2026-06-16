<script lang="ts">
	// App-themed toasts (shadcn-svelte style): the toast surface uses the app's own
	// popover/border tokens — the SAME neutral surface as dropdowns & popovers — via
	// Sonner's CSS variables, instead of svelte-sonner's stock "richColors" look
	// (which read as a foreign app). The app is dark-only (`<html class="dark">`).
	import { Toaster as Sonner, type ToasterProps } from 'svelte-sonner';

	let { ...restProps }: ToasterProps = $props();
</script>

<Sonner
	theme="dark"
	class="toaster group"
	style="--normal-bg: var(--popover); --normal-text: var(--popover-foreground); --normal-border: var(--border); --border-radius: var(--radius);"
	toastOptions={{
		classes: {
			toast: 'group-[.toaster]:shadow-lg group-[.toaster]:text-sm',
			title: 'group-[.toast]:font-medium',
			description: 'group-[.toast]:text-muted-foreground',
			actionButton:
				'group-[.toast]:bg-primary group-[.toast]:text-primary-foreground group-[.toast]:rounded-md group-[.toast]:text-xs group-[.toast]:font-medium',
			cancelButton:
				'group-[.toast]:bg-muted group-[.toast]:text-muted-foreground group-[.toast]:rounded-md'
		}
	}}
	{...restProps}
/>
