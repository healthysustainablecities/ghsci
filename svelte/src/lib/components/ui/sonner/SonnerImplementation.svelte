<script lang="ts">
	// App-themed toast implementation (shadcn-svelte style): the surface uses the app's own
	// popover/border tokens — the SAME neutral surface as dropdowns & popovers — via
	// Sonner's CSS variables, instead of svelte-sonner's stock "richColors" look
	// (which read as a foreign app).
	//
	// `theme` gets the RESOLVED theme, never `"system"`: sonner's own `system` mode
	// tracks the OS directly, which would ignore a user who has forced light or
	// dark. It sits after the spread so a caller can't override it by accident.
	// (Upstream wart, harmless: sonner's theme effect adds a matchMedia listener
	// without cleanup, so each flip leaks one — its handler early-returns unless
	// the theme is `system`, which ours never is.)
	import { Toaster as Sonner, type ToasterProps } from 'svelte-sonner';
	import { themeStore } from '#lib/stores/theme.svelte.js';

	let { ...restProps }: ToasterProps = $props();
</script>

<Sonner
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
	theme={themeStore.resolved}
/>
