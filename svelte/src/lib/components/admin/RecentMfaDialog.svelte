<script lang="ts">
	import * as AlertDialog from '#lib/components/ui/alert-dialog/index.js';
	import { recentMfa } from '#lib/admin/recentMfa.svelte.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { FieldError } from '#lib/components/ui/field-error/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import * as m from '#lib/paraglide/messages.js';

	// Mounted once per route surface that can start a challenge: by the admin
	// layout for its panels, by the project maintenance page for the global
	// operations exposed there, and by Preferences → Account for an administrator
	// closing their own account. Those surfaces never coexist in one route tree,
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

<!-- Escape closes it too, and is a cancel: the action waits on the answer. -->
<AlertDialog.Root bind:open={() => recentMfa.open, (open) => !open && cancel()}>
	<AlertDialog.Overlay />
	<AlertDialog.Content class="max-w-sm">
		<AlertDialog.Title>{m.mfa_title()}</AlertDialog.Title>
		<AlertDialog.Description>
			{m.mfa_description()}
		</AlertDialog.Description>

		<form class="space-y-4" onsubmit={submit}>
			<div class="space-y-2">
				<Label for="recent-mfa-code">
					{useRecovery ? m.mfa_recovery_code() : m.mfa_code()}
				</Label>
				<!-- Focused on open: the dialog interrupted something, and the one
						 thing to do here is type a code. -->
				<Input
					id="recent-mfa-code"
					bind:value={code}
					autocomplete="one-time-code"
					inputmode={useRecovery ? 'text' : 'numeric'}
					placeholder={useRecovery ? '' : '123456'}
					aria-invalid={!!recentMfa.error}
					aria-describedby={recentMfa.error ? 'recent-mfa-error' : undefined}
					autofocus
					required
				/>
				<FieldError id="recent-mfa-error" message={recentMfa.error} />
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
					{useRecovery ? m.mfa_use_authenticator() : m.mfa_use_recovery()}
				</button>
				<div class="flex gap-2">
					<Button type="button" variant="outline" size="sm" onclick={cancel}>
						{m.confirm_cancel()}
					</Button>
					<Button
						type="submit"
						size="sm"
						disabled={recentMfa.busy || !code.trim()}
						loading={recentMfa.busy}
					>
						{recentMfa.busy ? m.mfa_checking() : m.mfa_confirm()}
					</Button>
				</div>
			</div>
		</form>
	</AlertDialog.Content>
</AlertDialog.Root>
