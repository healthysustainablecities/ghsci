<script lang="ts">
	import { AlertDialog } from 'bits-ui';
	import { recentMfa } from '$lib/admin/recentMfa.svelte';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';

	// Mounted once per route surface that can start a challenge: by the admin
	// layout for its panels, and by the project maintenance page for the global
	// operations exposed there. Those surfaces never coexist in one route tree,
	// so there remains exactly one dialog for the session challenge.
	//
	// `AlertDialog`, the same primitive `ConfirmDialog` uses, rather than a
	// second dialog dependency. It is also the right one: this interrupts an
	// action the administrator started and must be answered, not dismissed by
	// clicking past it.
	//
	// It deliberately does NOT name the action it is guarding. The action retries
	// itself on success, so naming it would describe something already on screen.

	let code = $state('');
	let useRecovery = $state(false);

	async function submit(event: SubmitEvent) {
		event.preventDefault();
		await recentMfa.verify(code.trim(), { recovery: useRecovery });
		// Cleared only on success: a rejected code stays put so a typo is
		// corrected rather than retyped from scratch.
		if (!recentMfa.open) reset();
	}

	function reset() {
		code = '';
		useRecovery = false;
	}

	function cancel() {
		reset();
		// Cancelling hands the caller its ORIGINAL refusal back, so the panel
		// shows why nothing happened rather than silently doing nothing.
		recentMfa.cancel();
	}
</script>

<AlertDialog.Root bind:open={recentMfa.open}>
	<AlertDialog.Portal>
		<AlertDialog.Overlay
			class="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm data-[state=closed]:animate-out data-[state=open]:animate-in data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0"
		/>
		<AlertDialog.Content
			class="bg-card text-card-foreground fixed top-1/2 left-1/2 z-50 w-[calc(100%-2rem)] max-w-sm -translate-x-1/2 -translate-y-1/2 space-y-4 rounded-2xl border p-6 shadow-xl"
		>
			<AlertDialog.Title class="text-lg font-semibold tracking-tight">
				Confirm it is you
			</AlertDialog.Title>
			<AlertDialog.Description class="text-muted-foreground text-sm">
				This action changes accounts or access, so it needs a fresh check. You stay signed in, and
				it retries by itself.
			</AlertDialog.Description>

			<form class="space-y-4" onsubmit={submit}>
				<div class="space-y-2">
					<Label for="recent-mfa-code">
						{useRecovery ? 'Recovery code' : 'Authentication code'}
					</Label>
					<!-- Focused on open: the dialog interrupted something, and the one
						 thing to do here is type a code. -->
					<Input
						id="recent-mfa-code"
						bind:value={code}
						autocomplete="one-time-code"
						inputmode={useRecovery ? 'text' : 'numeric'}
						placeholder={useRecovery ? '' : '123456'}
						autofocus
						required
					/>
					{#if recentMfa.error}
						<p class="text-destructive text-xs" role="alert">{recentMfa.error}</p>
					{/if}
				</div>

				<div class="flex items-center justify-between gap-2">
					<button
						type="button"
						class="text-muted-foreground hover:text-foreground text-xs underline"
						onclick={() => {
							useRecovery = !useRecovery;
							code = '';
						}}
					>
						{useRecovery ? 'Use your authenticator' : 'Use a recovery code'}
					</button>
					<div class="flex gap-2">
						<Button type="button" variant="outline" size="sm" onclick={cancel}>Cancel</Button>
						<Button type="submit" size="sm" disabled={recentMfa.busy || !code.trim()}>
							{recentMfa.busy ? 'Checking…' : 'Confirm'}
						</Button>
					</div>
				</div>
			</form>
		</AlertDialog.Content>
	</AlertDialog.Portal>
</AlertDialog.Root>
