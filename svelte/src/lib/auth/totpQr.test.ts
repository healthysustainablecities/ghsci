import { describe, expect, it } from 'vitest';
import { encode } from 'uqr';

// The setup screen used to print a 32-character base32 key and tell the user to
// type it in. Every authenticator app is built around scanning, so that was the
// fallback presented as the instruction — and the first person to meet it could
// not complete enrolment. These pin the two properties the screen depends on.
describe('TOTP enrolment QR', () => {
	const uri =
		'otpauth://totp/GHSCI:someone@example.org?secret=OCTXVLQANW5NUGYV234DJUMMAGUOWDEY&issuer=GHSCI';

	it('encodes a provisioning URI to a square module matrix', () => {
		const qr = encode(uri, { border: 2 });

		expect(qr.size).toBeGreaterThan(20);
		expect(qr.data).toHaveLength(qr.size);
		for (const row of qr.data) expect(row).toHaveLength(qr.size);
		expect(qr.data.flat().some(Boolean)).toBe(true);
	});

	it('carries the whole URI, not a truncation', () => {
		// A longer account label must still encode — silently overflowing the
		// chosen version would produce a QR that scans to a broken secret.
		const long = uri.replace('someone@example.org', 'a'.repeat(64) + '@example.org');

		expect(() => encode(long, { border: 2 })).not.toThrow();
		expect(encode(long, { border: 2 }).size).toBeGreaterThan(encode(uri, { border: 2 }).size);
	});
});
