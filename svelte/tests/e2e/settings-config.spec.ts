import { test, expect } from './fixtures';
import { collectConsoleErrors } from './fixtures';

// Tier 3's reason to exist, stated plainly: this page renders under the app's real
// CSP, and the Vitest tiers never do. The YAML editor was absent from every real
// browser for as long as it has existed — ajv compiled the schema with `new Function`,
// `script-src 'self'` blocked it, the throw unwound the effect flush that would have
// mounted CodeMirror, and the unit tests stayed green throughout.
test.describe('The project file', () => {
	test('mounts the YAML editor under the real CSP', async ({ page, project }) => {
		const errors = collectConsoleErrors(page); // before goto — the throw is on first load
		await page.goto(`/projects/${project.id}/settings/project/file`);

		// The editor itself, not its shell: the heading and buttons rendered fine
		// throughout the bug, which is what made it look like a data problem.
		await expect(page.locator('.cm-content')).toBeVisible();

		expect(
			errors.filter((e) => /compiling schema|unsafe-eval|EvalError/i.test(e)),
			'schema compilation must not require eval'
		).toEqual([]);
	});

	test('reports schema violations against the section they belong to', async ({
		page,
		project
	}) => {
		await page.goto(`/projects/${project.id}/settings/project/file`);
		const editor = page.locator('.cm-content');
		await expect(editor).toBeVisible();

		// Replace the document with one that is parseable YAML but violates the schema.
		// `codename` is required, so dropping everything but a name leaves the config
		// incomplete without tripping the parse linter.
		await editor.click();
		await page.keyboard.press('ControlOrMeta+a');
		await page.keyboard.type('name: e2e schema probe\n');

		// The pill must name a count, not the vacuous "No issues found" it showed while
		// no validator existed at all.
		await expect(page.getByText(/sections? to complete/i)).toBeVisible();
	});
});
