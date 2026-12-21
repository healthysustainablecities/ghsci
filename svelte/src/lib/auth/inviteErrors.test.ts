import { describe, expect, it } from 'vitest';
import { inviteFailureMessage } from './inviteErrors';

describe('inviteFailureMessage', () => {
	it('names the wrong origin on a 403 rather than blaming the invite', () => {
		// The bug this exists to prevent: told "invalid", the user asks for a
		// new token, which fails the same way. The message has to point at the
		// address bar, and say the invitation itself is fine.
		const message = inviteFailureMessage(403, 'http://127.0.0.1:5180');
		expect(message).toContain('http://127.0.0.1:5180');
		expect(message).toContain('your invitation is fine');
		expect(message).not.toContain('expired');
	});

	it('treats 503 as retry-later, not as a dead invitation', () => {
		expect(inviteFailureMessage(503, 'http://localhost:5180')).toContain('in a moment');
	});

	it('falls back to invalid/expired for the genuine cases', () => {
		for (const status of [404, 400, 410]) {
			expect(inviteFailureMessage(status, 'http://localhost:5180')).toContain(
				'may have expired or already been used'
			);
		}
	});

	it('no answer from the server says nothing about the invitation', () => {
		const message = inviteFailureMessage(undefined, 'https://x');
		expect(message).toMatch(/could not reach the server/i);
		expect(message).not.toMatch(/not valid/);
	});
});
