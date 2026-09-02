import type { FullResult, Reporter, TestCase, TestResult } from '@playwright/test/reporter';

/** A required journey that silently skips is a false-green release gate. */
export default class NoSkippedTestsReporter implements Reporter {
	private skipped: string[] = [];

	onTestEnd(test: TestCase, result: TestResult): void {
		if (result.status === 'skipped') this.skipped.push(test.titlePath().join(' › '));
	}

	async onEnd(result: FullResult): Promise<{ status: 'failed' } | void> {
		if (this.skipped.length === 0) return;
		console.error(`\nRequired browser journeys skipped:\n- ${this.skipped.join('\n- ')}`);
		if (result.status !== 'failed' && result.status !== 'timedout') return { status: 'failed' };
	}
}
