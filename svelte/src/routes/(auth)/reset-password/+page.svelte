<script lang="ts">
	// Forgotten password (21_MULTI_USER.md §4.5). Without a token: ask for the
	// link. With one, from the mail: choose the new password. As on
	// /signup/confirm the token rides in the URL FRAGMENT, is stripped at once,
	// and nothing is requested on load, so mail scanners cannot use the link up.
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import { api } from '#lib/api/client.js';
	import { problemMessage, settled } from '#lib/api/submit.js';
	import {
		isEmail,
		isPasswordRefused,
		isPasswordTooShort,
		takeFragmentToken,
		unansweredMessage
	} from '#lib/auth/credentials.js';
	import AuthField from '#lib/components/auth/AuthField.svelte';
	import AuthFrame from '#lib/components/auth/AuthFrame.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Input, PasswordInput } from '#lib/components/ui/input/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { authStore } from '#lib/stores/auth.svelte.js';

	let token = $state<string | null>(null);
	let email = $state('');
	let password = $state('');
	let sentTo = $state<string | null>(null);
	let error = $state<string | null>(null);
	/** Of the one field on screen. */
	let fieldError = $state<string | null>(null);
	let busy = $state(false);

	// Also on `hashchange`: opening the mailed link in the tab that asked for
	// it changes only the fragment, so the page does not load again.
	function readToken() {
		const mailed = takeFragmentToken();
		if (!mailed) return;
		token = mailed;
		sentTo = null;
		error = fieldError = null;
	}

	readToken();

	async function request(event: SubmitEvent) {
		event.preventDefault();
		error = fieldError = null;
		const address = email.trim();
		if (!isEmail(address)) {
			fieldError = m.reset_invalid_email();
			return;
		}
		busy = true;
		const { error: err, response } = await settled(
			api.POST('/api/v1/auth/password-reset', {
				body: { email: address }
			})
		);
		busy = false;
		if (err) {
			error = unansweredMessage(response) ?? m.reset_failed();
			return;
		}
		sentTo = address;
	}

	async function choose(event: SubmitEvent) {
		event.preventDefault();
		error = fieldError = null;
		if (isPasswordTooShort(password)) {
			fieldError = m.reset_password_too_short();
			return;
		}
		busy = true;
		const {
			data,
			error: err,
			response
		} = await settled(
			api.POST('/api/v1/auth/password-reset/confirm', {
				body: { token: token as string, password }
			})
		);
		busy = false;
		if (!data) {
			if (response?.status === 404) {
				// Back to the first form: a new link is one step away.
				token = null;
				password = '';
				error = m.reset_link_invalid();
			} else if (isPasswordRefused(err)) fieldError = problemMessage(err, m.reset_failed());
			else if (response?.status === 429) error = m.login_too_many_attempts();
			else error = problemMessage(err, m.reset_failed());
			return;
		}
		authStore.setUser(data);
		if (data.mfa_required) {
			await goto('/login');
			return;
		}
		toast.success(m.reset_done());
		await goto('/');
	}
</script>

<svelte:window onhashchange={readToken} />
<svelte:head><title>{m.reset_page_title()}</title></svelte:head>

<AuthFrame
	title={token ? m.reset_choose_title() : m.reset_title()}
	intro={token || sentTo ? undefined : m.reset_body()}
	back={!token}
>
	{#if sentTo}
		<InlineMessage
			variant="success"
			title={m.signup_check_title()}
			description={m.reset_check_body({ email: sentTo })}
		/>
	{:else}
		<form class="space-y-4" onsubmit={token ? choose : request} novalidate>
			{#if token}
				<AuthField
					id="new-password"
					label={m.reset_new_password()}
					hint={m.signup_password_hint()}
					error={fieldError}
				>
					{#snippet children(field)}
						<PasswordInput {...field} bind:value={password} autocomplete="new-password" required />
					{/snippet}
				</AuthField>
			{:else}
				<AuthField id="reset-email" label={m.signup_email()} error={fieldError}>
					{#snippet children(field)}
						<Input
							{...field}
							type="email"
							bind:value={email}
							autocomplete="username"
							maxlength={320}
							required
						/>
					{/snippet}
				</AuthField>
			{/if}
			{#if error}
				<InlineMessage variant="error" title={error} />
			{/if}
			<Button type="submit" class="w-full" disabled={busy}>
				{token ? m.reset_choose_submit() : m.reset_submit()}
			</Button>
		</form>
	{/if}
</AuthFrame>
