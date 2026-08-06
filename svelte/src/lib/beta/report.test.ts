import { describe, expect, it } from 'vitest';
import { emailReportUrl } from './report';

describe('emailReportUrl', () => {
	const url = emailReportUrl(['GHSCI: 1.2.3', 'Incident: abc']);
	const body = decodeURIComponent(new URL(url).search.split('&body=')[1]);

	it('addresses the beta mailbox', () => {
		expect(url.startsWith('mailto:rossano.schifanella@unito.it?')).toBe(true);
	});

	it('asks for expected, actual and reproducibility, and carries the diagnostics', () => {
		expect(body).toContain('What you expected to happen:');
		expect(body).toContain('What happened instead');
		expect(body).toContain('Does it happen again when you retry');
		expect(body).toContain('GHSCI: 1.2.3');
	});

	it('encodes spaces as %20, not +, which mail clients render literally', () => {
		expect(url).not.toContain('+');
	});
});
