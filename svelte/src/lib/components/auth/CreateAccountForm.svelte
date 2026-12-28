<script lang="ts">
	import { api } from '#lib/api/client.js';
	import { problemMessage, settled } from '#lib/api/submit.js';
	import { isEmail, isPasswordRefused, isPasswordTooShort } from '#lib/auth/credentials.js';
	import AuthField from '#lib/components/auth/AuthField.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input, PasswordInput } from '#lib/components/ui/input/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';

	// "Create my account" — the server answers the same 202 whether the address
	// is approved or not, so the confirmation panel must not say which it was.
	let email = $state('');
	let password = $state('');
	// Honeypot, as in RequestAccessForm.
	let company = $state('');
	let busy = $state(false);
	let sentTo = $state<string | null>(null);
	let error = $state<string | null>(null);
	let emailError = $state<string | null>(null);
	let passwordError = $state<string | null>(null);

	async function submit(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		const address = email.trim();
		emailError = isEmail(address) ? null : m.reset_invalid_email();
		passwordError = isPasswordTooShort(password) ? m.reset_password_too_short() : null;
		if (emailError || passwordError) return;
		busy = true;
		const { error: err, response } = await settled(
			api.POST('/api/v1/auth/signup', {
				body: { email: address, password, company: company || null }
			})
		);
		busy = false;
		if (err) {
			const why =
				response?.status === 429
					? m.auth_too_many_requests()
					: problemMessage(err, m.signup_failed());
			if (isPasswordRefused(err)) passwordError = why;
			else error = why;
			return;
		}
		sentTo = address;
	}
</script>

{#if sentTo}
	<InlineMessage
		variant="success"
		title={m.signup_check_title()}
		description={m.signup_check_body({ email: sentTo })}
	/>
{:else}
	<form class="space-y-4" onsubmit={submit} novalidate>
		<AuthField id="signup-email" label={m.signup_email()} error={emailError}>
			{#snippet children(field)}
				<Input
					{...field}
					type="email"
					bind:value={email}
					autocomplete="email"
					maxlength={320}
					required
				/>
			{/snippet}
		</AuthField>
		<AuthField
			id="signup-password"
			label={m.signup_password()}
			hint={m.signup_password_hint()}
			error={passwordError}
		>
			{#snippet children(field)}
				<PasswordInput {...field} bind:value={password} autocomplete="new-password" required />
			{/snippet}
		</AuthField>

		<div class="hidden" aria-hidden="true">
			<label for="signup-company">{m.signup_honeypot()}</label>
			<input id="signup-company" bind:value={company} tabindex="-1" autocomplete="off" />
		</div>

		<p class="text-muted-foreground text-xs">
			{m.signup_hint()}
		</p>

		{#if error}
			<InlineMessage variant="error" title={error} />
		{/if}

		<Button type="submit" class="w-full" disabled={busy}>
			{busy ? m.auth_sending() : m.signup_submit()}
		</Button>
	</form>
{/if}
