import { beforeEach, describe, expect, test } from 'vitest';
import { IssuedInvites, LIFETIME_MS, MAX_ENTRIES, type IssuedInvite } from './issuedInvites.svelte';
import type { Invite } from './inviteTable';

// A controllable clock: the lifetime is the thing worth asserting, and a test
// that asserts it by waiting an hour asserts the wall clock instead.
let now = 1_700_000_000_000;
const clock = () => now;

function store() {
	return new IssuedInvites(clock);
}

function entry(overrides: Partial<IssuedInvite> = {}): IssuedInvite {
	return {
		id: 'i-1',
		email: 'ada@example.org',
		role: 'member',
		url: 'https://ghsci.example/invite#token=SECRET',
		expiresAt: new Date(now + 7 * 24 * 3600 * 1000).toISOString(),
		issuedAt: now,
		delivery: 'manual',
		purpose: 'invite',
		...overrides
	};
}

function row(overrides: Partial<Invite> = {}): Invite {
	return {
		id: 'i-1',
		email: 'ada@example.org',
		role: 'member',
		purpose: 'invite',
		created_at: new Date(now).toISOString(),
		expires_at: new Date(now + 7 * 24 * 3600 * 1000).toISOString(),
		accepted_at: null,
		revoked_at: null,
		delivery_state: 'manual',
		delivery_last_attempt_at: null,
		delivery_error: null,
		...overrides
	} as Invite;
}

beforeEach(() => {
	now = 1_700_000_000_000;
});

describe('holding issued links', () => {
	test('newest first, and a rotation replaces its own entry', () => {
		// Same `id`, new token: showing both would offer a link the newer one has
		// already killed.
		const s = store();
		s.add(entry({ id: 'a' }));
		s.add(entry({ id: 'b' }));
		s.add(entry({ id: 'a', url: 'https://ghsci.example/invite#token=ROTATED' }));

		expect(s.list.map((held) => held.id)).toEqual(['a', 'b']);
		expect(s.list[0].url).toContain('ROTATED');
	});

	test('the cap drops the oldest', () => {
		const s = store();
		for (let i = 0; i < MAX_ENTRIES + 3; i++) s.add(entry({ id: `i-${i}` }));

		expect(s.list).toHaveLength(MAX_ENTRIES);
		expect(s.list.at(-1)?.id).toBe('i-3');
	});

	test('dismiss removes one, clear removes all', () => {
		const s = store();
		s.add(entry({ id: 'a' }));
		s.add(entry({ id: 'b' }));

		s.dismiss('a');
		expect(s.list.map((held) => held.id)).toEqual(['b']);
		s.clear();
		expect(s.list).toEqual([]);
	});
});

describe('the display lifetime', () => {
	test('a link leaves after an hour, while the invitation stays valid', () => {
		// The point of the whole mechanism: the INVITATION is good for seven days
		// and is untouched here — only the recoverable copy of its link expires.
		const s = store();
		s.add(entry());

		now += LIFETIME_MS - 1_000;
		s.prune();
		expect(s.list).toHaveLength(1);

		now += 2_000;
		s.prune();
		expect(s.list).toEqual([]);
	});

	test('an invitation that expires first takes its link with it', () => {
		const s = store();
		s.add(entry({ expiresAt: new Date(now + 60_000).toISOString() }));

		now += 120_000;
		s.prune();
		expect(s.list).toEqual([]);
	});
});

describe('pruning against the server list', () => {
	test('accepted and revoked rows lose their link', () => {
		const s = store();
		s.add(entry({ id: 'accepted' }));
		s.add(entry({ id: 'revoked' }));
		s.add(entry({ id: 'live' }));

		s.prune([
			row({ id: 'accepted', accepted_at: new Date(now).toISOString() }),
			row({ id: 'revoked', revoked_at: new Date(now).toISOString() }),
			row({ id: 'live' })
		]);

		expect(s.list.map((held) => held.id)).toEqual(['live']);
	});

	test('a row absent from the page is kept, not dropped', () => {
		// The list is keyset-paged. Treating "not on this page" as "gone" would
		// delete a link the administrator has not used yet.
		const s = store();
		s.add(entry({ id: 'elsewhere' }));

		s.prune([row({ id: 'unrelated' })]);
		expect(s.list.map((held) => held.id)).toEqual(['elsewhere']);
	});
});

describe('identity', () => {
	test('a second administrator does not inherit the first one’s links', () => {
		const s = store();
		s.forIdentity('admin-a');
		s.add(entry());

		s.forIdentity('admin-b');
		expect(s.list).toEqual([]);
	});

	test('the same administrator keeps them, and a first sighting clears nothing', () => {
		const s = store();
		s.add(entry());

		s.forIdentity('admin-a'); // first time the identity is established
		expect(s.list).toHaveLength(1);
		s.forIdentity('admin-a');
		expect(s.list).toHaveLength(1);
	});
});

describe('persistence', () => {
	test('nothing reaches web storage', () => {
		// The property this store exists to keep: the server holds only a SHA-256
		// of the token, and a copy written to disk here would undo that.
		sessionStorage.clear();
		localStorage.clear();

		const s = store();
		s.add(entry());

		expect(sessionStorage.length).toBe(0);
		expect(localStorage.length).toBe(0);
	});
});
