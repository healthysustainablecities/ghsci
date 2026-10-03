import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.fn();
vi.mock('#lib/api/client.js', () => ({ api: { GET: get } }));

const { authStore } = await import('./auth.svelte');
const { isAuthPath } = await import('#lib/nav/authPaths.js');

describe('authStore.hydrate', () => {
	beforeEach(() => get.mockReset());

	it('maps 404 to `disabled`, not `anonymous`', async () => {
		// The load-bearing distinction: a deployment with GHSCI_AUTH__MODE=disabled
		// mounts no auth routes, so /me 404s. Treating that as "not signed in"
		// would redirect a single-tenant deployment to a login page that cannot
		// work.
		get.mockResolvedValue({ data: undefined, response: { status: 404 } });
		await authStore.hydrate();
		expect(authStore.phase).toBe('disabled');
		expect(authStore.user).toBeNull();
	});

	it('maps 401 to `anonymous`', async () => {
		get.mockResolvedValue({ data: undefined, response: { status: 401 } });
		await authStore.hydrate();
		expect(authStore.phase).toBe('anonymous');
	});

	it('maps an auth-service failure to `unavailable`, not `anonymous`', async () => {
		get.mockResolvedValue({ data: undefined, response: { status: 503 } });
		await authStore.hydrate();
		expect(authStore.phase).toBe('unavailable');
		expect(authStore.user).toBeNull();
		expect(authStore.hydrating).toBe(false);
	});

	it('maps an mfa_required user to `pending_mfa`', async () => {
		get.mockResolvedValue({
			data: { id: 'u1', email: 'a@x.it', display_name: null, role: 'admin', mfa_required: true },
			response: { status: 200 }
		});
		await authStore.hydrate();
		expect(authStore.phase).toBe('pending_mfa');
		expect(authStore.isAdmin).toBe(true);
	});

	it('maps a verified user to `authenticated`', async () => {
		get.mockResolvedValue({
			data: { id: 'u1', email: 'a@x.it', display_name: null, role: 'member', mfa_required: false },
			response: { status: 200 }
		});
		await authStore.hydrate();
		expect(authStore.phase).toBe('authenticated');
		expect(authStore.isAdmin).toBe(false);
	});

	it('discards a response whose identity has been superseded', async () => {
		// A slow /me started as user A must not populate the store after a
		// sign-out/sign-in moved the generation on (§9.3).
		let release: (v: unknown) => void = () => {};
		get.mockReturnValue(
			new Promise((resolve) => {
				release = resolve;
			})
		);
		const inflight = authStore.hydrate();
		authStore.clear(); // identity changes while the request is in the air
		release({
			data: {
				id: 'stale',
				email: 's@x.it',
				display_name: null,
				role: 'admin',
				mfa_required: false
			},
			response: { status: 200 }
		});
		await inflight;
		expect(authStore.user).toBeNull();
		expect(authStore.phase).toBe('anonymous');
	});
});

describe('isAuthPath', () => {
	it('matches the routes that render outside the app shell', () => {
		expect(isAuthPath('/login')).toBe(true);
		expect(isAuthPath('/invite')).toBe(true);
		expect(isAuthPath('/login/')).toBe(true);
	});

	it('does not match app routes', () => {
		expect(isAuthPath('/')).toBe(false);
		expect(isAuthPath('/projects/abc')).toBe(false);
		// Guard against a prefix-match bug letting a real route escape the gate.
		expect(isAuthPath('/loginsomething')).toBe(false);
	});
});
