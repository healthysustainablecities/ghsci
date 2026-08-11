<script lang="ts" module>
	// shadcn-style badge. The status vocabulary is the app's SEMANTIC tokens
	// (`--ok` / `--busy` / `--attention` / `--destructive`), not raw palette
	// colours, so a theme change moves the badges with everything else and dark
	// mode is already answered — each token ships its own `-foreground` pair.
	//
	// Every variant pairs a 10% tint with the darker `-foreground` text rather
	// than tinted text on tinted background: a status is the one thing in a table
	// row carrying a decision, and it has to clear WCAG 1.4.3 (4.5:1) at 12px.
	import type { HTMLAnchorAttributes, HTMLAttributes } from 'svelte/elements';
	import { type VariantProps, tv } from 'tailwind-variants';
	import { cn, type WithElementRef } from '$lib/utils.js';

	export const badgeVariants = tv({
		base: "inline-flex w-fit shrink-0 items-center justify-center gap-1 overflow-hidden rounded-md border px-1.5 py-0.5 text-xs font-medium whitespace-nowrap [&>svg]:pointer-events-none [&>svg:not([class*='size-'])]:size-3",
		variants: {
			variant: {
				default: 'bg-primary text-primary-foreground border-transparent',
				secondary: 'bg-secondary text-secondary-foreground border-transparent',
				outline: 'text-foreground border-border',
				ok: 'border-ok/30 bg-ok/10 text-ok-foreground',
				busy: 'border-busy/30 bg-busy/10 text-busy-foreground',
				attention: 'border-attention/35 bg-attention/10 text-attention-foreground',
				destructive: 'border-destructive/35 bg-destructive/10 text-destructive'
			}
		},
		defaultVariants: {
			variant: 'outline'
		}
	});

	export type BadgeVariant = NonNullable<VariantProps<typeof badgeVariants>['variant']>;

	export type BadgeProps = WithElementRef<HTMLAttributes<HTMLSpanElement>> &
		WithElementRef<HTMLAnchorAttributes> & {
			variant?: BadgeVariant;
		};
</script>

<script lang="ts">
	let {
		ref = $bindable(null),
		class: className,
		variant = 'outline',
		href,
		children,
		...restProps
	}: BadgeProps = $props();
</script>

<svelte:element
	this={href ? 'a' : 'span'}
	bind:this={ref}
	data-slot="badge"
	{href}
	class={cn(badgeVariants({ variant }), className)}
	{...restProps}
>
	{@render children?.()}
</svelte:element>
