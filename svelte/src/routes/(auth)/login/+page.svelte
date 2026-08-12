<script lang="ts">
	// Password login, then the §4.9 TOTP challenge for administrators. Errors
	// render in-page — the 401 middleware excludes /auth/* so a wrong password
	// does not bounce us away mid-attempt.
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { api } from '$lib/api/client';
	import { oauthFailureMessage } from '$lib/auth/oauthErrors';
	import { authStore } from '$lib/stores/auth.svelte';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import ProviderButtons from '$lib/components/auth/ProviderButtons.svelte';
	import RequestAccessForm from '$lib/components/auth/RequestAccessForm.svelte';
	import TemplateShowcase from '$lib/components/auth/TemplateShowcase.svelte';
	import { encode } from 'uqr';

	let email = $state('');
	let password = $state('');
	let code = $state('');
	let recoveryCode = $state('');
	let useRecovery = $state(false);
	let step = $state<'password' | 'totp'>('password');
	let error = $state<string | null>(null);
	let busy = $state(false);

	// Enrollment material, shown exactly once when this administrator has no
	// authenticator yet (§4.9). `null` means "already enrolled — just verify".
	let enrollSecret = $state<string | null>(null);
	let enrollQr = $state<{ size: number; data: boolean[][] } | null>(null);
	let recoveryCodes = $state<string[]>([]);

	// The landing page has two jobs: sign in the people who have an account, and
	// tell everybody else what this is and how to get one. `panel` is which of
	// the two the visitor is looking at.
	let panel = $state<'sign-in' | 'request-access'>('sign-in');
	// The card's two modes. A visitor either signs in / asks for access, or looks
	// at the worked example — never both at once, which is what made this a
	// two-column page competing with itself.
	let view = $state<'auth' | 'template'>('auth');

	// Arriving already mid-challenge — e.g. straight from accepting an invite,
	// which leaves a pending_mfa session in the cookie jar. Skip the password
	// step rather than making the user retype what they just set.
	onMount(() => {
		if (authStore.phase === 'pending_mfa') void beginTotp();
	});

	// Arriving from a FAILED OAuth callback. The server redirects here with a
	// slug for every provider failure — a browser is mid-navigation, so JSON
	// would strand it — and until this existed nobody read the parameter: the
	// invitee landed on a login page they could not use, with no explanation.
	// Derived rather than assigned in `onMount`, so a second failed attempt in
	// the same session replaces the message instead of leaving the first one.
	const oauthError = $derived(oauthFailureMessage(page.url.searchParams.get('error')));

	/** Entering the TOTP step: try to enroll. 200 = this admin has no
	 *  authenticator yet, so show the secret + recovery codes; 409 = already
	 *  confirmed, so go straight to code entry. */
	async function beginTotp() {
		step = 'totp';
		const { data, response } = await api.POST('/api/v1/auth/totp/enroll');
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

	async function submitPassword(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		busy = true;
		const { data, error: err } = await api.POST('/api/v1/auth/login', {
			body: { email, password }
		});
		busy = false;
		if (err || !data) {
			error = 'Incorrect email or password.';
			return;
		}
		authStore.setUser(data);
		if (data.mfa_required) {
			await beginTotp();
			return;
		}
		await goto(nextTarget());
	}

	async function submitTotp(event: SubmitEvent) {
		event.preventDefault();
		error = null;
		busy = true;
		const { data, error: err } = await api.POST('/api/v1/auth/totp/verify', {
			body: useRecovery ? { recovery_code: recoveryCode } : { code }
		});
		busy = false;
		if (err || !data) {
			error = useRecovery ? 'Invalid recovery code.' : 'Invalid authentication code.';
			return;
		}
		authStore.setUser(data);
		await goto(nextTarget());
	}
</script>

<!-- The ordinary auth-page shape: one centred column, one card. A logged-out
	 visitor has exactly two things to do — sign in (or ask to), or look at what
	 this produces — so the card has two modes rather than the page having two
	 columns. -->
<div class="mx-auto w-full max-w-md space-y-6">
	<div class="space-y-1 text-center">
		<h1 class="text-2xl font-bold tracking-tight">GHSCI</h1>
		<p class="text-muted-foreground text-sm">Global Healthy &amp; Sustainable City Indicators</p>
	</div>

	<div class="bg-card space-y-5 rounded-xl border p-6 shadow-sm">
		{#if view === 'template'}
			<TemplateShowcase onBack={() => (view = 'auth')} />
		{:else}
			{#if step === 'password'}
				<div class="bg-muted/50 grid grid-cols-2 gap-1 rounded-lg p-1 text-sm">
					<button
						type="button"
						class={panel === 'sign-in'
							? 'bg-background rounded-md py-1.5 font-medium shadow-sm'
							: 'text-muted-foreground hover:text-foreground rounded-md py-1.5'}
						onclick={() => (panel = 'sign-in')}
					>
						Sign in
					</button>
					<button
						type="button"
						class={panel === 'request-access'
							? 'bg-background rounded-md py-1.5 font-medium shadow-sm'
							: 'text-muted-foreground hover:text-foreground rounded-md py-1.5'}
						onclick={() => (panel = 'request-access')}
					>
						Request access
					</button>
				</div>
			{/if}

			{#if error}
				<InlineMessage variant="error" title={error} />
			{:else if oauthError}
				<InlineMessage variant="error" title={oauthError} />
			{/if}

			{#if step === 'password' && panel === 'request-access'}
				<RequestAccessForm />
			{:else if step === 'password'}
				<form class="space-y-4" onsubmit={submitPassword}>
					<div class="space-y-2">
						<Label for="email">Email</Label>
						<Input id="email" type="email" bind:value={email} autocomplete="username" required />
					</div>
					<div class="space-y-2">
						<Label for="password">Password</Label>
						<Input
							id="password"
							type="password"
							bind:value={password}
							autocomplete="current-password"
							required
						/>
					</div>
					<Button type="submit" class="w-full" disabled={busy}>Sign in</Button>
				</form>
				<ProviderButtons next={nextTarget()} />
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
								 and a dark-mode inversion is a scan that silently fails. -->
							<svg
								class="mx-auto block h-40 w-40 rounded bg-white p-2"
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
							<p class="text-xs font-medium">Recovery codes — save these now, shown once:</p>
							<code class="bg-muted block rounded px-2 py-1 font-mono text-xs break-all">
								{recoveryCodes.join('  ')}
							</code>
						{/if}
					</div>
				{/if}
				<form class="space-y-4" onsubmit={submitTotp}>
					{#if useRecovery}
						<div class="space-y-2">
							<Label for="recovery">Recovery code</Label>
							<Input
								id="recovery"
								bind:value={recoveryCode}
								autocomplete="one-time-code"
								required
							/>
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
		{/if}
	</div>

	{#if view === 'auth' && step === 'password'}
		<p class="text-muted-foreground text-center text-sm">
			Invitation-only.
			<button
				type="button"
				class="text-foreground underline underline-offset-4"
				onclick={() => (view = 'template')}
			>
				See what it produces
			</button>
		</p>
	{/if}
</div>
