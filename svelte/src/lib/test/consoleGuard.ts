// Installed by `vitest-setup-console.ts` in both test projects: a test fails on
// any console.error or console.warn it did not declare. Svelte's dev warnings (a
// binding to a non-reactive property, a state mutation it cannot track) and the
// errors a store logs and then swallows all arrive this way, and a passing test
// otherwise hides every one of them.
import { afterEach, beforeEach } from 'vitest';

const original = { error: console.error.bind(console), warn: console.warn.bind(console) };
let declared: { pattern: RegExp; seen: boolean }[] = [];
let unexpected: string[] = [];

/** Declare console output this test produces on purpose, such as a store logging
 *  the failure the test feeds it. The test fails if the output never appears. */
export function expectConsoleOutput(pattern: RegExp): void {
	declared.push({ pattern, seen: false });
}

function describe(value: unknown): string {
	if (value instanceof Error) return value.message;
	if (typeof value === 'string') return value;
	try {
		return JSON.stringify(value);
	} catch {
		return String(value);
	}
}

for (const level of ['error', 'warn'] as const) {
	console[level] = (...args: unknown[]) => {
		original[level](...args);
		const text = args.map(describe).join(' ');
		const match = declared.find(({ pattern }) => pattern.test(text));
		if (match) match.seen = true;
		else unexpected.push(`console.${level}: ${text}`);
	};
}

beforeEach(() => {
	declared = [];
	unexpected = [];
});

// A throw, not an `expect`: an assertion here would count towards
// `requireAssertions` and let a test that asserts nothing pass.
afterEach(() => {
	const missing = declared
		.filter(({ seen }) => !seen)
		.map(({ pattern }) => `never logged: ${pattern}`);
	const problems = [...unexpected, ...missing];
	if (problems.length) throw new Error(`Console output did not match:\n${problems.join('\n')}`);
});
