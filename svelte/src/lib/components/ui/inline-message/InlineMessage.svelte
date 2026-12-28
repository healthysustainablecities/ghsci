<script lang="ts" module>
	import type { Component } from 'svelte';
	import type { HTMLAttributes } from 'svelte/elements';
	import type { VariantProps } from 'tailwind-variants/lite';
	import { cn, tv, type WithElementRef } from '#lib/utils.js';

	type InlineMessageVariant = 'info' | 'warning' | 'error' | 'success';

	export const inlineMessageVariants = tv({
		slots: {
			root: 'grid grid-cols-[auto_1fr] items-start gap-x-3 gap-y-2 rounded-lg border px-4 py-3 text-sm',
			icon: 'mt-0.5 size-4 shrink-0',
			title: 'font-medium',
			description: 'text-muted-foreground mt-0.5',
			action:
				'text-foreground col-start-2 inline-flex w-fit text-sm font-medium underline underline-offset-4'
		},
		variants: {
			variant: {
				info: {
					root: 'border-sky-500/25 bg-sky-500/10 text-sky-500'
				},
				warning: {
					root: 'border-amber-500/30 bg-amber-500/10 text-amber-500'
				},
				error: {
					root: 'border-destructive/35 bg-destructive/10 text-destructive'
				},
				success: {
					root: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-500'
				}
			}
		},
		defaultVariants: {
			variant: 'info'
		}
	});

	type InlineMessageProps = WithElementRef<HTMLAttributes<HTMLDivElement>> & {
		variant?: NonNullable<VariantProps<typeof inlineMessageVariants>['variant']>;
		title: string;
		description?: string;
		actionHref?: string;
		actionLabel?: string;
		/** Alternative to `actionHref` when the action performs work rather than
		 *  navigating (e.g. launching a run). Ignored if `actionHref` is set. */
		onAction?: () => void;
		actionDisabled?: boolean;
		/** Render a close button. Only pass it where the message is genuinely
		 *  optional to read — an overlay the user needs out of the way. A message
		 *  that IS the state of the surface (empty, blocked) must not be dismissible. */
		onDismiss?: () => void;
	};
</script>

<script lang="ts">
	import { AlertCircle, AlertTriangle, CheckCircle2, Info, X } from '@lucide/svelte';

	let {
		ref = $bindable(null),
		variant = 'info',
		title,
		description = '',
		actionHref = '',
		actionLabel = '',
		onAction,
		actionDisabled = false,
		onDismiss,
		children,
		class: className,
		...restProps
	}: InlineMessageProps = $props();

	const defaults: Record<InlineMessageVariant, Component> = {
		info: Info,
		warning: AlertTriangle,
		error: AlertCircle,
		success: CheckCircle2
	};
	const styles = $derived(inlineMessageVariants({ variant }));
	const IconComponent = $derived(defaults[variant]);
	const role = $derived(variant === 'error' || variant === 'warning' ? 'alert' : 'status');
</script>

<div
	bind:this={ref}
	data-slot="inline-message"
	{role}
	aria-live={variant === 'error' || variant === 'warning' ? 'assertive' : 'polite'}
	class={cn(styles.root(), className)}
	{...restProps}
>
	<IconComponent class={styles.icon()} />
	<div class="min-w-0 flex-1">
		<!-- The close button rides in the title row rather than as a third grid child:
			 a third track keeps its column gap even when empty, padding every
			 non-dismissible message on the right for nothing. -->
		<div class="flex items-start gap-2">
			<p class={cn(styles.title(), 'text-foreground min-w-0 flex-1')}>{title}</p>
			{#if onDismiss}
				<button
					type="button"
					onclick={onDismiss}
					aria-label="Dismiss"
					class="text-muted-foreground hover:text-foreground focus-visible:ring-ring -mt-1 -mr-1 shrink-0 rounded p-1 focus-visible:ring-2 focus-visible:outline-hidden"
				>
					<X class="size-4" />
				</button>
			{/if}
		</div>
		{#if description}
			<p class={styles.description()}>{description}</p>
		{/if}
	</div>
	{#if children}
		<div class="text-foreground col-start-2">{@render children()}</div>
	{/if}
	{#if actionHref && actionLabel}
		<a href={actionHref} class={styles.action()}>
			{actionLabel}
		</a>
	{:else if onAction && actionLabel}
		<button
			type="button"
			class={cn(styles.action(), 'disabled:opacity-50')}
			onclick={onAction}
			disabled={actionDisabled}
		>
			{actionLabel}
		</button>
	{/if}
</div>
