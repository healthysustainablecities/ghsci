<script lang="ts">
	import * as AlertDialog from '#lib/components/ui/alert-dialog/index.js';
	import { buttonVariants } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { around } from '#lib/i18n/around.js';
	import * as m from '#lib/paraglide/messages.js';

	// A single reusable confirmation dialog (shadcn-style over bits-ui's
	// AlertDialog). `open` is two-way bound (the bits-ui-idiomatic controlled
	// pattern) so the parent toggles it and Cancel/Escape/overlay close it back.
	// Confirming closes it too: bits-ui's AlertDialog.Action is a plain button
	// that leaves the dialog open.
	//
	// `requireText` opts into a type-to-confirm guard for high-stakes actions
	// (e.g. factory reset): the confirm button stays disabled until the user
	// types the exact phrase. Omit it for ordinary confirmations.
	let {
		open = $bindable(false),
		title,
		description,
		confirmLabel = m.confirm_delete(),
		destructive = true,
		requireText,
		onconfirm
	}: {
		open?: boolean;
		title: string;
		description?: string;
		confirmLabel?: string;
		destructive?: boolean;
		requireText?: string;
		onconfirm: () => void;
	} = $props();

	const uid = $props.id();
	let typed = $state('');
	// Reset the typed phrase whenever the dialog (re)opens so a prior attempt
	// never leaves the confirm button pre-enabled.
	$effect(() => {
		if (open) typed = '';
	});
	const confirmDisabled = $derived(requireText != null && typed !== requireText);
	const [typeBefore, typeAfter] = around((text) => m.confirm_type({ text }));
</script>

<AlertDialog.Root bind:open>
	<AlertDialog.Overlay />
	<AlertDialog.Content>
		<AlertDialog.Title>{title}</AlertDialog.Title>
		{#if description}
			<AlertDialog.Description>
				{description}
			</AlertDialog.Description>
		{/if}
		{#if requireText != null}
			<div class="space-y-2">
				<p id={uid} class="text-muted-foreground text-sm">
					{typeBefore}<span class="text-foreground font-mono font-semibold">
						{requireText}
					</span>{typeAfter}
				</p>
				<Input
					bind:value={typed}
					aria-labelledby={uid}
					placeholder={requireText}
					autocomplete="off"
				/>
			</div>
		{/if}
		<div class="flex justify-end gap-3 pt-2">
			<AlertDialog.Cancel class={buttonVariants({ variant: 'outline', size: 'sm' })}>
				{m.confirm_cancel()}
			</AlertDialog.Cancel>
			<AlertDialog.Action
				class={buttonVariants({ variant: destructive ? 'destructive' : 'default', size: 'sm' })}
				disabled={confirmDisabled}
				onclick={() => {
					onconfirm();
					open = false;
				}}
			>
				{confirmLabel}
			</AlertDialog.Action>
		</div>
	</AlertDialog.Content>
</AlertDialog.Root>
