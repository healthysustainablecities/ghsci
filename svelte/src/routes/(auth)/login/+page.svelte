<script lang="ts">
	// Password login, then the §4.9 TOTP challenge for administrators. Errors
	// render in-page — the 401 middleware excludes /auth/* so a wrong password
	// does not bounce us away mid-attempt.
	import { goto } from '$app/navigation';
	import { match } from '$app/paths';
	import { page } from '$app/state';
	import { api } from '#lib/api/client.js';
	import { settled } from '#lib/api/submit.js';
	import { oauthFailureMessage } from '#lib/auth/oauthErrors.js';
	import ProviderButtons from '#lib/components/auth/ProviderButtons.svelte';
	import CreateAccountForm from '#lib/components/auth/CreateAccountForm.svelte';
	import RequestAccessForm from '#lib/components/auth/RequestAccessForm.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Input, PasswordInput } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import { onMount, untrack } from 'svelte';
	import { encode } from 'uqr';

	let email = $state('');
	let password = $state('');
	let code = $state('');
	let recoveryCode = $state('');
	let useRecovery = $state(false);
	let step = $state<'password' | 'totp'>('password');
	let error = $state<string | null>(null);
	let errorHint = $state<string | undefined>();
	let busy = $state(false);

	// Enrollment material, shown exactly once when this administrator has no
	// authenticator yet (§4.9). `null` means "already enrolled — just verify".
	let enrollSecret = $state<string | null>(null);
	let enrollQr = $state<{ size: number; data: boolean[][] } | null>(null);
	let recoveryCodes = $state<string[]>([]);

	// The landing page has two jobs: sign in the people who have an account, and
	// tell everybody else what this is and how to get one. `panel` is which of
	// the two the visitor is looking at. The second tab's CONTENT follows
	// `signup` at render time, so a click before /providers answers still
	// lands on the right form.
	let panel = $state<'sign-in' | 'other'>('sign-in');
	// Mail works → the second tab is Create account; otherwise Request access.
	// A failed lookup behaves as signup=false.
	let signup = $state(false);

	// Arriving already mid-challenge — e.g. straight from accepting an invite,
	// which leaves a pending_mfa session in the cookie jar. Skip the password
	// step rather than making the user retype what they just set.
	// An effect, not onMount: on a direct load or reload of /login the page
	// mounts before /auth/me has answered, and the phase arrives afterwards.
	$effect(() => {
		if (authStore.phase === 'pending_mfa' && untrack(() => step) === 'password') void beginTotp();
	});
	onMount(() => {
		void api.GET('/api/v1/auth/providers').then(({ data }) => {
			signup = data?.signup === true;
			if (signup && page.url.searchParams.get('tab') === 'create-account') {
				panel = 'other';
			}
		});
	});

	function showPanel(next: typeof panel) {
		panel = next;
		// A refused sign-in says nothing about the other form.
		error = null;
	}

	// Arriving from a FAILED OAuth callback. The server redirects here with a
	// slug for every provider failure — a browser is mid-navigation, so JSON
	// would strand it — and until this existed nobody read the parameter: the
	// invitee landed on a login page they could not use, with no explanation.
	// Derived rather than assigned in `onMount`, so a second failed attempt in
	// the same session replaces the message instead of leaving the first one.
	const failedProvider = $derived.by(() => {
		const p = page.url.searchParams.get('provider');
		return p === 'google' || p === 'github' ? p : null;
	});
	const oauthError = $derived(
		oauthFailureMessage(page.url.searchParams.get('error'), failedProvider)
	);

	/** Entering the TOTP step: try to enroll. 200 = this admin has no
	 *  authenticator yet, so show the secret + recovery codes; 409 = already
	 *  confirmed, so go straight to code entry. */
	async function beginTotp() {
		step = 'totp';
		const { data, response } = await settled(api.POST('/api/v1/auth/totp/enroll'));
		// 409 = already enrolled. Anything else leaves no code that could be
		// accepted — most often the pending session is gone — so asking for
		// one would be a dead end.
		if (response?.status !== 200 && response?.status !== 409) {
			if (response?.status === 401) authStore.clear();
			step = 'password';
			error = response?.status === 401 ? m.login_session_expired() : m.reset_failed();
			return;
		}
		if (response.status === 200 && data) {
			// The provisioning URI carries the shared secret; surfacing it as text
			// (rather than pulling in a QR dependency) keeps this to zero new
			// packages — every authenticator app accepts manual entry.
			enrollSecret = new URL(data.provisioning_uri).searchParams.get('secret');
			// Scanning is the flow every authenticator app is built around;
			// typing a 32-character base32 key by hand is the fallback, not the
			// instruction. Rendered from the SAME provisioning URI the server
			// issued, in the browser — the secret is never sent anywhere to be
			// turned into an image.
			enrollQr = encode(data.provisioning_uri, { border: 2 });
			recoveryCodes = data.recovery_codes;
		}
	}

	function nextTarget(): string {
		const next = page.url.searchParams.get('next');
		return next && next.startsWith('/') && !next.startsWith('//') ? next : '/';
	}

	// `goto` rejects an address that matches no route, and `next` is whichever
	// address sent the visitor here, typos included.
	async function continueToNext(): Promise<void> {
		const next = nextTarget();
		await goto((await match(next)) ? next : '/');
	}

	async function submitPassword(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		errorHint = undefined;
		busy = true;
		const {
			data,
			error: err,
			response
		} = await settled(
			api.POST('/api/v1/auth/login', {
				body: { email, password }
			})
		);
		busy = false;
		if (err || !data) {
			if (response?.status === 429) {
				error = m.login_too_many_attempts();
				return;
			}
			if (!response || response.status >= 500) {
				error = m.reset_failed();
				return;
			}
			error = 'Incorrect email or password.';
			// Shown to everyone: the server must not say which addresses are
			// waiting for their confirmation.
			if (signup) errorHint = m.login_unconfirmed_hint();
			return;
		}
		authStore.setUser(data);
		if (data.mfa_required) {
			await beginTotp();
			return;
		}
		await continueToNext();
	}

	async function submitTotp(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		busy = true;
		const {
			data,
			error: err,
			response
		} = await settled(
			api.POST('/api/v1/auth/totp/verify', {
				body: useRecovery ? { recovery_code: recoveryCode } : { code }
			})
		);
		busy = false;
		if (err || !data) {
			if (!response || response.status >= 500) error = m.reset_failed();
			else if (response.status === 429) error = m.login_too_many_attempts();
			else error = useRecovery ? 'Invalid recovery code.' : 'Invalid authentication code.';
			return;
		}
		authStore.setUser(data);
		await continueToNext();
	}
</script>

<svelte:head><title>{m.login_page_title()}</title></svelte:head>

<!-- The ordinary auth-page shape: one centred column, one card. A logged-out
	 visitor has exactly one thing to do — sign in, or ask to. -->
<div class="mx-auto w-full max-w-md space-y-6">
	<div class="space-y-1 text-center">
		<h1 class="text-2xl font-bold tracking-tight">GHSCI</h1>
		<p class="text-muted-foreground text-sm">Global Healthy &amp; Sustainable City Indicators</p>
	</div>

	<div class="bg-card space-y-5 rounded-xl border p-6 shadow-sm">
		{#if step === 'password'}
			<div class="bg-muted/50 grid grid-cols-2 gap-1 rounded-lg p-1 text-sm">
				<button
					type="button"
					class={panel === 'sign-in'
						? 'bg-background rounded-md py-1.5 font-medium shadow-sm'
						: 'text-muted-foreground hover:text-foreground rounded-md py-1.5'}
					aria-pressed={panel === 'sign-in'}
					onclick={() => showPanel('sign-in')}
				>
					Sign in
				</button>
				<button
					type="button"
					class={panel !== 'sign-in'
						? 'bg-background rounded-md py-1.5 font-medium shadow-sm'
						: 'text-muted-foreground hover:text-foreground rounded-md py-1.5'}
					aria-pressed={panel !== 'sign-in'}
					onclick={() => showPanel('other')}
				>
					{signup ? 'Create account' : 'Request access'}
				</button>
			</div>
		{/if}

		{#if error}
			<InlineMessage variant="error" title={error} description={errorHint} />
		{:else if oauthError}
			<InlineMessage variant="error" title={oauthError} />
			{#if failedProvider}
				<!-- A link, like the buttons: see ProviderButtons. No email in the URL. -->
				<a
					class="text-sm underline"
					href={`/api/v1/auth/oauth/${failedProvider}/start?next=${encodeURIComponent(nextTarget())}`}
				>
					{m.login_try_again()}
				</a>
			{/if}
		{/if}

		{#if step === 'password' && panel === 'other'}
			{#if signup}
				<CreateAccountForm />
			{:else}
				<RequestAccessForm />
			{/if}
		{:else if step === 'password'}
			<ProviderButtons next={nextTarget()} divider={{ label: 'or' }} />
			<form class="space-y-4" onsubmit={submitPassword}>
				<div class="space-y-2">
					<Label for="email">Email</Label>
					<Input id="email" type="email" bind:value={email} autocomplete="username" required />
				</div>
				<div class="space-y-2">
					<Label for="password">Password</Label>
					<PasswordInput
						id="password"
						bind:value={password}
						autocomplete="current-password"
						required
					/>
				</div>
				<Button type="submit" class="w-full" disabled={busy}>Sign in</Button>
				{#if signup}
					<!-- Same condition as Create account: the reset link is mailed. -->
					<p class="text-center text-sm">
						<a class="underline" href="/reset-password">{m.login_forgot_password()}</a>
					</p>
				{/if}
			</form>
		{:else}
			{#if enrollSecret}
				<!-- First sign-in for this administrator: the authenticator secret and
					 recovery codes are shown exactly once (§4.9). -->
				<div class="space-y-3 rounded-md border p-3">
					<p class="text-sm font-medium">Set up your authenticator</p>
					<p class="text-muted-foreground text-xs">
						Scan this with your authenticator app, then enter the 6-digit code it shows.
					</p>
					{#if enrollQr}
						<!-- Drawn from uqr's module matrix rather than its SVG string, so
							 there is no `{@html}` to justify. Always black on white, never
							 themed: a QR needs real contrast in the light the camera sees,
							 and a dark-mode inversion is a scan that silently fails —
							 `forced-color-adjust-none` keeps forced-colours mode from
							 repainting it to the system palette for the same reason. -->
						<svg
							class="forced-color-adjust-none mx-auto block h-40 w-40 rounded bg-white p-2"
							viewBox="0 0 {enrollQr.size} {enrollQr.size}"
							role="img"
							aria-label="Authenticator setup QR code"
						>
							{#each enrollQr.data as row, y (y)}
								{#each row as filled, x (x)}
									{#if filled}
										<rect {x} {y} width="1" height="1" fill="#000" />
									{/if}
								{/each}
							{/each}
						</svg>
					{/if}
					<details class="text-xs">
						<summary class="text-muted-foreground cursor-pointer">
							Can't scan? Enter this key by hand
						</summary>
						<code class="bg-muted mt-2 block rounded px-2 py-1 font-mono text-xs break-all">
							{enrollSecret}
						</code>
					</details>
					{#if recoveryCodes.length}
						<p id="recovery-codes" class="text-xs font-medium">
							Recovery codes — save these now, shown once:
						</p>
						<!-- Each code on its own numbered line. A phone too narrow for
							 its 39 characters wraps it between groups of four, under
							 its own number, never inside a group: a code cut at any
							 character is copied or written down wrong. -->
						<ol
							aria-labelledby="recovery-codes"
							class="bg-muted list-decimal space-y-0.5 rounded py-1 pr-2 pl-7 font-mono text-xs"
						>
							{#each recoveryCodes as recovery (recovery)}
								{@const groups = recovery.split('-')}
								<li>
									{#each groups as group, i (i)}<span class="inline-block">
											{group}{i < groups.length - 1 ? '-' : ''}
										</span>{/each}
								</li>
							{/each}
						</ol>
					{/if}
				</div>
			{/if}
			<form class="space-y-4" onsubmit={submitTotp}>
				{#if useRecovery}
					<div class="space-y-2">
						<Label for="recovery">Recovery code</Label>
						<Input id="recovery" bind:value={recoveryCode} autocomplete="one-time-code" required />
					</div>
				{:else}
					<div class="space-y-2">
						<Label for="code">Authentication code</Label>
						<Input
							id="code"
							inputmode="numeric"
							bind:value={code}
							autocomplete="one-time-code"
							required
						/>
					</div>
				{/if}
				<Button type="submit" class="w-full" disabled={busy}>Verify</Button>
				<button
					type="button"
					class="text-muted-foreground hover:text-foreground text-xs underline"
					onclick={() => {
						useRecovery = !useRecovery;
						error = null;
					}}
				>
					{useRecovery ? 'Use an authenticator code' : 'Use a recovery code instead'}
				</button>
			</form>
		{/if}
	</div>
	<p class="text-center text-xs">
		<a class="text-muted-foreground hover:text-foreground underline" href="/accessibility">
			{m.a11y_title()}
		</a>
	</p>
</div>
