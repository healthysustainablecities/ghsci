<script lang="ts">
	import { AlertDialog } from 'bits-ui';
	import { buttonVariants } from '$lib/components/ui/button';
	import { cn } from '$lib/utils';

	// A single reusable confirmation dialog (shadcn-style over bits-ui's
	// AlertDialog). `open` is two-way bound (the bits-ui-idiomatic controlled
	// pattern) so the parent toggles it and Cancel/Escape/overlay close it back.
	let {
		open = $bindable(false),
		title,
		description,
		confirmLabel = 'Delete',
		destructive = true,
		onconfirm
	}: {
		open?: boolean;
		title: string;
		description?: string;
		confirmLabel?: string;
		destructive?: boolean;
		onconfirm: () => void;
	} = $props();
</script>

<AlertDialog.Root bind:open>
	<AlertDialog.Portal>
		<AlertDialog.Overlay
			class="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm data-[state=closed]:animate-out data-[state=open]:animate-in data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0"
		/>
		<AlertDialog.Content
			class="bg-card text-card-foreground fixed top-1/2 left-1/2 z-50 w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 space-y-4 rounded-2xl border p-6 shadow-xl"
		>
			<AlertDialog.Title class="text-lg font-semibold tracking-tight">{title}</AlertDialog.Title>
			{#if description}
				<AlertDialog.Description class="text-muted-foreground text-sm">
					{description}
				</AlertDialog.Description>
			{/if}
			<div class="flex justify-end gap-3 pt-2">
				<AlertDialog.Cancel class={cn(buttonVariants({ variant: 'outline', size: 'sm' }))}>
					Cancel
				</AlertDialog.Cancel>
				<AlertDialog.Action
					class={cn(
						buttonVariants({ variant: destructive ? 'destructive' : 'default', size: 'sm' })
					)}
					onclick={onconfirm}
				>
					{confirmLabel}
				</AlertDialog.Action>
			</div>
		</AlertDialog.Content>
	</AlertDialog.Portal>
</AlertDialog.Root>
