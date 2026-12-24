import { beforeEach, expect, test, vi } from 'vitest';

const mocks = vi.hoisted(() => ({ post: vi.fn() }));

vi.mock('#lib/api/client.js', () => ({ api: { POST: mocks.post } }));

import { isRecentMfaProblem, recentMfa, withRecentMfa } from './recentMfa.svelte';

const REFUSED = { error: { code: 'recent_mfa_required', title: 'Recent authentication required' } };
const OK = { data: { ok: true }, error: undefined };

beforeEach(() => {
	mocks.post.mockReset().mockResolvedValue(OK);
	recentMfa.cancel(); // no dialog left open from a previous test
	recentMfa.error = null;
});

test('a call that succeeds is never prompted', async () => {
	const call = vi.fn().mockResolvedValue(OK);

	expect(await withRecentMfa(call)).toBe(OK);
	expect(call).toHaveBeenCalledTimes(1);
	expect(recentMfa.open).toBe(false);
});

test('any other failure passes straight through', async () => {
	// Only `recent_mfa_required` opens the dialog. Prompting for a 409 would ask
	// the administrator to authenticate their way past a refusal that is not
	// about authentication.
	const conflict = { error: { code: 'last_active_admin' } };
	const call = vi.fn().mockResolvedValue(conflict);

	expect(await withRecentMfa(call)).toBe(conflict);
	expect(call).toHaveBeenCalledTimes(1);
	expect(recentMfa.open).toBe(false);
});

test('the refusal prompts, and the action retries itself once verified', async () => {
	// The whole point: the administrator does not sign out, and does not have to
	// remember what they were doing.
	const call = vi.fn().mockResolvedValueOnce(REFUSED).mockResolvedValueOnce(OK);

	const inflight = withRecentMfa(call);
	await vi.waitFor(() => expect(recentMfa.open).toBe(true));
	await recentMfa.verify('123456');

	expect(await inflight).toBe(OK);
	expect(call).toHaveBeenCalledTimes(2);
	expect(recentMfa.open).toBe(false);
});

test('cancelling returns the original refusal, so the caller still explains itself', async () => {
	const call = vi.fn().mockResolvedValue(REFUSED);

	const inflight = withRecentMfa(call);
	await vi.waitFor(() => expect(recentMfa.open).toBe(true));
	recentMfa.cancel();

	expect(await inflight).toBe(REFUSED);
	expect(call).toHaveBeenCalledTimes(1);
});

test('a wrong code keeps the dialog open rather than dropping the action', async () => {
	mocks.post.mockResolvedValueOnce({
		data: undefined,
		error: { code: 'invalid_credentials' },
		response: { status: 401 }
	});
	const call = vi.fn().mockResolvedValueOnce(REFUSED).mockResolvedValueOnce(OK);

	const inflight = withRecentMfa(call);
	await vi.waitFor(() => expect(recentMfa.open).toBe(true));

	await recentMfa.verify('000000');
	expect(recentMfa.open).toBe(true);
	expect(recentMfa.error).toMatch(/not valid/);

	await recentMfa.verify('123456');
	expect(await inflight).toBe(OK);
});

test('a recovery code is sent as one, not as a TOTP code', async () => {
	const call = vi.fn().mockResolvedValueOnce(REFUSED).mockResolvedValueOnce(OK);
	const inflight = withRecentMfa(call);
	await vi.waitFor(() => expect(recentMfa.open).toBe(true));

	await recentMfa.verify('abcd-efgh', { recovery: true });

	expect(mocks.post.mock.calls[0][1].body).toEqual({ recovery_code: 'abcd-efgh' });
	await inflight;
});

test('a response from the previous identity cannot mutate a new challenge', async () => {
	let release: ((value: typeof OK) => void) | undefined;
	mocks.post.mockReturnValueOnce(
		new Promise((resolve) => {
			release = resolve;
		})
	);
	const oldChallenge = recentMfa.challenge();
	const oldVerify = recentMfa.verify('123456');

	recentMfa.reset();
	const newChallenge = recentMfa.challenge();
	release?.(OK);
	await oldVerify;

	expect(await oldChallenge).toBe(false);
	expect(recentMfa.open).toBe(true);
	recentMfa.cancel();
	expect(await newChallenge).toBe(false);
});

test('isRecentMfaProblem keys on the code, not the wording', () => {
	// The message is for humans and will be reworded. Matching on it would
	// disable the prompt silently the first time someone improves it.
	expect(isRecentMfaProblem({ code: 'recent_mfa_required' })).toBe(true);
	expect(isRecentMfaProblem({ title: 'Recent authentication required' })).toBe(false);
	expect(isRecentMfaProblem(undefined)).toBe(false);
	expect(isRecentMfaProblem(null)).toBe(false);
});

test('a lockout says to wait, not that the code is wrong', async () => {
	// 12 wrong codes lock verification for 30 s; the right code is then refused
	// too, and "not valid" would be false.
	mocks.post.mockResolvedValue({
		error: { code: 'rate_limited' },
		response: { status: 429 }
	});
	void recentMfa.challenge();
	await recentMfa.verify('123456');

	expect(recentMfa.error).toMatch(/Too many attempts/);
	recentMfa.cancel();
});

test('a network failure leaves the prompt usable', async () => {
	mocks.post.mockRejectedValue(new TypeError('Failed to fetch'));
	void recentMfa.challenge();
	await recentMfa.verify('123456').catch(() => {});

	expect(recentMfa.busy).toBe(false);
	expect(recentMfa.error).not.toBeNull();
	recentMfa.cancel();
});
