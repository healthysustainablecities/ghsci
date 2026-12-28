<script lang="ts">
	// Accept an invitation (21_MULTI_USER.md §4.5). The raw token arrives in the
	// URL FRAGMENT (`/invite#token=...`) — never a query param — so it is never
	// sent to the server in a request line and never lands in an access log or
	// browser history. We read it, strip it immediately with replaceState, probe
	// it by POST, then accept by POST.
	import { goto } from '$app/navigation';
	import { api } from '#lib/api/client.js';
	import { problemMessage, settled } from '#lib/api/submit.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { PasswordInput } from '#lib/components/ui/input/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import AuthField from '#lib/components/auth/AuthField.svelte';
	import AuthFrame from '#lib/components/auth/AuthFrame.svelte';
	import ProviderButtons from '#lib/components/auth/ProviderButtons.svelte';
	import {
		isPasswordRefused,
		isPasswordTooShort,
		takeFragmentToken
	} from '#lib/auth/credentials.js';
	import { inviteFailureMessage } from '#lib/auth/inviteErrors.js';
	import * as m from '#lib/paraglide/messages.js';

	let token = $state<string | null>(null);
	let email = $state('');
	let existingAccount = $state(false);
	let password = $state('');
	let confirm = $state('');
	let error = $state<string | null>(null);
	let passwordError = $state<string | null>(null);
	let confirmError = $state<string | null>(null);
	let loading = $state(true);
	let busy = $state(false);

	/** Read the token out of the fragment and probe it.
	 *
	 *  Also on `hashchange`: pasting a fresh invite URL into a tab already on
	 *  /invite changes only the fragment, so the page does not load again and
	 *  would keep refusing a link that is perfectly good.
	 */
	async function readInviteFromFragment() {
		loading = true;
		error = null;
		token = takeFragmentToken();
		if (!token) {
			error = m.invite_token_missing();
			loading = false;
			return;
		}
		const {
			data,
			error: err,
			response
		} = await settled(
			api.POST('/api/v1/auth/invites/probe', {
				body: { token }
			})
		);
		loading = false;
		if (err || !data) {
			error = inviteFailureMessage(response?.status, window.location.origin);
			token = null;
			return;
		}
		email = data.email;
		existingAccount = data.existing_account;
	}

	void readInviteFromFragment();

	async function accept(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		passwordError = isPasswordTooShort(password) ? m.reset_password_too_short() : null;
		confirmError = !passwordError && password !== confirm ? m.invite_passwords_differ() : null;
		if (passwordError || confirmError) return;
		busy = true;
		const {
			data,
			error: err,
			response
		} = await settled(
			api.POST('/api/v1/auth/invites/accept', {
				body: { token: token as string, password }
			})
		);
		busy = false;
		if (err || !data) {
			// Same three cases as the probe: a refused origin or an unreachable
			// store must not be reported as a spent invitation.
			// Otherwise the server says which it is: a refused password leaves
			// the invitation good, so "ask for a new one" would be wrong there.
			if (!response || response.status === 403 || response.status === 503)
				error = inviteFailureMessage(response?.status, window.location.origin);
			else if (response.status === 429) error = m.login_too_many_attempts();
			else if (isPasswordRefused(err)) passwordError = problemMessage(err);
			else error = problemMessage(err, m.invite_accept_failed());
			return;
		}
		authStore.setUser(data);
		// An admin now goes through TOTP enrollment on the login route's TOTP
		// step; a member lands in the app.
		await goto(data.mfa_required ? '/login' : '/');
	}
</script>

<svelte:window onhashchange={() => void readInviteFromFragment()} />

<svelte:head>
	<title>{existingAccount ? m.reset_page_title() : m.invite_page_title()}</title>
</svelte:head>

<AuthFrame
	title={existingAccount ? m.reset_title() : m.invite_title()}
	intro={email ? m.invite_for({ email }) : undefined}
	back={!loading && !token}
>
	{#if error}
		<InlineMessage variant="error" title={error} />
	{/if}

	{#if loading}
		<LoadingState size="inline" message={m.invite_checking()} />
	{:else if token}
		<form class="space-y-4" onsubmit={accept}>
			<AuthField
				id="password"
				label={m.login_password()}
				hint={m.signup_password_hint()}
				error={passwordError}
			>
				{#snippet children(field)}
					<PasswordInput {...field} bind:value={password} autocomplete="new-password" required />
				{/snippet}
			</AuthField>
			<AuthField id="confirm" label={m.invite_confirm_password()} error={confirmError}>
				{#snippet children(field)}
					<PasswordInput {...field} bind:value={confirm} autocomplete="new-password" required />
				{/snippet}
			</AuthField>
			<Button type="submit" class="w-full" disabled={busy}>
				{existingAccount ? m.invite_reset_submit() : m.signup_submit()}
			</Button>
		</form>
		<!-- The probe above set the one-time invite-flow cookie; OAuth start
			 consumes it, so the provider link carries no invite token (§4.5). -->
		<ProviderButtons divider={{ label: m.login_or_continue(), above: true }} />
	{/if}
</AuthFrame>
