# Web compliance, plan 1 of 5: accessibility markup and CSS — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix review findings F1, F2, F3, F4, F5, F7, F8 (spec workstreams W1–W5), each behind an automatic guard that fails CI if it returns.

**Architecture:** Fixes go in the most central place available (base CSS in `app.css`, the `ui/` primitives, shared class tables). Guards are local ESLint rules in `svelte/eslint-rules/` (one shared `ghsci` plugin object), a `node --test` CSS check, and deterministic Playwright tests under emulated forced colours plus an extra axe pass for page structure.

**Tech Stack:** SvelteKit 3 / Svelte 5, Tailwind v4, ESLint 10 flat config with `svelte-eslint-parser`, Vitest browser mode (Chromium), Playwright + `@axe-core/playwright`, Paraglide messages.

**Spec:** `docs/superpowers/specs/2026-11-12-web-compliance-design.md` (W1–W5). Later plans: 2 i18n (W9–W11), 3 security (W6), 4 vitals (W8), 5 native dialogs (W7).

## Global Constraints

- Work on a branch (`superpowers:using-git-worktrees`), never on `main`. One commit per task.
- All commands run from `svelte/` unless stated.
- Every task ends green on: `npm run lint`, `npm run check`, `node --test 'scripts/*.test.mjs'`, and the tests it names.
- New ESLint rules ship with **zero** suppressions: fix every existing case before enabling. Do not add entries to `eslint-suppressions.json`.
- New user-visible text is a message in `messages/en.json` (sorted: run `npm run i18n -- --sort`); `npm run i18n` must stay clean. Spanish for new keys is plan 2's job; do not hand-write `es.json` entries here.
- No visual change at default settings except 9 px and 10 px text growing to 11 px (`0.6875rem`).
- Do not rename existing message keys.
- `ghsci` is ONE plugin object shared by every config block (flat config rejects two different objects under one plugin name).
- Accessibility rules live in `docs/architecture/18_FRONTEND_ARCHITECTURE.md` § Accessibility; each task adds its bullet there.

## Review Focus

1. Focus inside third-party widgets (MapLibre controls, schema-form widgets) under forced colours: the `app.css` safety net must cover them — Task 2's walk includes the Analysis map controls and a schema-form settings page.
2. A user who raised the browser's default font size: `text-2xs` must scale with it — Task 5 asserts 20 px root → 13.75 px.
3. Dark OS theme plus forced colours: the QR stays black on white — Task 4 asserts computed `forced-color-adjust: none` and a white background.
4. Variant and `!important` spellings of banned classes (`md:focus-visible:outline-none`, `!outline-none`, `text-[10.5px]`) must be caught, and look-alikes (`outline-hidden`, `text-[0.6875rem]`) must pass — Tasks 1 and 5 rule tests.
5. Journeys other than those touched here also get the new axe structure rules — Task 3 runs the full deterministic e2e suite and fixes every report.

---

### Task 1: Shared `ghsci` plugin, class-token helper, `no-outline-none` rule

**Files:**
- Create: `svelte/eslint-rules/_classTokens.js`
- Create: `svelte/eslint-rules/no-outline-none.js`
- Create: `svelte/eslint-rules/index.js`
- Modify: `svelte/eslint.config.js` (import the plugin from `index.js`; the `no-raw-text` block uses it)
- Test: `svelte/scripts/no-outline-none.test.mjs`

**Interfaces:**
- Produces:
  - `utilityOf(token: string): string` — the utility with variant prefixes (`a:b:`, split on `:` outside `[...]`) and a leading `!` stripped. `utilityOf('md:focus-visible:!outline-none') === 'outline-none'`; `utilityOf('text-[length:var(--x)]') === 'text-[length:var(--x)]'`.
  - `classTokenVisitors(onToken: (node, token: string, utility: string) => void): Record<string, (node) => void>` — visits string `Literal`, `TemplateElement` (cooked value) and `SvelteLiteral` nodes, splits values on whitespace, calls `onToken` per token.
  - `eslint-rules/index.js` default export `{ rules: { 'no-raw-text': …, 'no-outline-none': … } }`; later tasks add rules here.
  - Rule `ghsci/no-outline-none`, messageId `outline`, message: `"outline-none removes the focus outline in forced colours: use outline-hidden."`

- [ ] **Step 1: Write the failing rule test** in `scripts/no-outline-none.test.mjs`, modelled on `scripts/no-raw-text.test.mjs` (RuleTester + `svelte-eslint-parser`).

```js
valid: [
  { code: '<button class="outline-hidden focus-visible:ring-2">x</button>' },
  { code: '<script>const c = cn("outline-hidden", "ring-2");</script>' },
  { code: '<div class="outline-none-ish"></div>' },          // not the utility
  { code: '<script>const doc = "outline";</script>' }
],
invalid: [
  { code: '<button class="outline-none">x</button>', errors: [{ messageId: 'outline' }] },
  { code: '<a class="focus:outline-none">x</a>', errors: [{ messageId: 'outline' }] },
  { code: '<a class="md:focus-visible:!outline-none">x</a>', errors: [{ messageId: 'outline' }] },
  { code: '<script>const c = cn("ring-2 outline-none");</script>', errors: [{ messageId: 'outline' }] },
  { code: '<script>const c = `px-2 ${x} focus-visible:outline-none`;</script>', errors: [{ messageId: 'outline' }] }
]
```

- [ ] **Step 2: Run it to verify it fails**

Run: `node --test scripts/no-outline-none.test.mjs`
Expected: FAIL, cannot find module `../eslint-rules/no-outline-none.js`.

- [ ] **Step 3: Implement `_classTokens.js`, `no-outline-none.js`, `index.js`**; switch `eslint.config.js` to `import ghsci from './eslint-rules/index.js'` and use `plugins: { ghsci }` in the existing `no-raw-text` block. Do not enable the new rule yet.

- [ ] **Step 4: Run tests and lint**

Run: `node --test 'scripts/*.test.mjs' && npm run lint`
Expected: all PASS; lint output unchanged.

- [ ] **Step 5: Commit**

```bash
git add eslint-rules scripts/no-outline-none.test.mjs eslint.config.js
git commit -m "lint: shared ghsci plugin and no-outline-none rule"
```

### Task 2: Focus visible in forced colours (W1)

**Files:**
- Modify: every file listed by `grep -rlE "(^|[\s\"'\`:])outline-none" src --include=*.svelte --include=*.ts` (44 files at plan time, 57 occurrences, including all of `src/lib/components/ui/*` and `src/routes/+layout.svelte`)
- Modify: `svelte/src/app.css` (forced-colours focus safety net)
- Modify: `svelte/eslint.config.js` (new block enabling `ghsci/no-outline-none` for `src/**/*.{svelte,ts}`, ui included, tests excluded)
- Modify: `docs/architecture/18_FRONTEND_ARCHITECTURE.md` § Accessibility
- Test: `svelte/tests/e2e/deterministic/forced-colors.spec.ts` (create)

**Interfaces:**
- Consumes: rule `ghsci/no-outline-none` (Task 1).
- Produces: `forced-colors.spec.ts` with helper `focusStops(page: Page, presses: number): Promise<{ element: string; outlineStyle: string; outlineWidth: string }[]>` — Task 4 adds tests to the same file.

- [ ] **Step 1: Write the failing e2e test** `forced-colors.spec.ts`, importing `test`/`expect` from `./fixtures` and `installArtifactFixture`, `ARTIFACT_SCENARIOS`, `FIXTURE_PROJECT_ID` from `./artifact-fixtures`.

```ts
test('every keyboard focus stop shows an outline in forced colours', async ({ page }) => {
  await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
  await page.emulateMedia({ forcedColors: 'active' });
  for (const path of [
    `/projects/${FIXTURE_PROJECT_ID}`,
    `/projects/${FIXTURE_PROJECT_ID}/analysis`,
    `/projects/${FIXTURE_PROJECT_ID}/settings/open-space`   // schema-driven form widgets
  ]) {
    await page.goto(path);
    const stops = await focusStops(page, 40);
    expect(stops.length, path).toBeGreaterThan(5);
    expect(stops.filter((s) => s.outlineStyle === 'none' || parseFloat(s.outlineWidth) === 0), path)
      .toEqual([]);
  }
});
```

`focusStops` presses Tab `presses` times; after each press, if `document.activeElement` is not `body`, records a short description (`tagName#id.class[0]` + accessible name if any) and its computed `outline-style` / `outline-width`; de-duplicates by element.

- [ ] **Step 2: Run it to verify it fails**

Run: `npx playwright test tests/e2e/deterministic/forced-colors.spec.ts`
Expected: FAIL, the filtered list contains the skip link, buttons and inputs with `outlineStyle: "none"`.

- [ ] **Step 3: Replace `outline-none` with `outline-hidden` everywhere** (keep any variant prefix: `focus:outline-none` → `focus:outline-hidden`, `focus-visible:outline-none` → `focus-visible:outline-hidden`). Mechanical; no other class changes.

- [ ] **Step 4: Add the safety net** at the end of `app.css`, outside any `@layer` (unlayered, so it beats utilities):

```css
@media (forced-colors: active) {
	:focus-visible {
		outline: 2px solid Highlight;
		outline-offset: 2px;
	}
}
```

- [ ] **Step 5: Enable the rule** in a new `eslint.config.js` block: `files: ['src/**/*.{svelte,ts}']`, `ignores: ['src/**/*.test.*', 'src/lib/test/**']`, `plugins: { ghsci }`, `rules: { 'ghsci/no-outline-none': 'error' }`.

- [ ] **Step 6: Run the gates**

Run: `npm run lint && npm run check && npx playwright test tests/e2e/deterministic/forced-colors.spec.ts`
Expected: PASS; lint reports no `ghsci/no-outline-none` error.

- [ ] **Step 7: Document** in `18_FRONTEND_ARCHITECTURE.md` § Accessibility, after "Visible focus indicators on every focusable element.":
  "Focus rings are `outline-hidden` plus a ring, never `outline-none`: in forced colours a ring (a box-shadow) disappears and only the outline remains. `ghsci/no-outline-none` enforces it; `app.css` draws a `Highlight` outline on `:focus-visible` in forced colours for third-party markup."

- [ ] **Step 8: Commit**

```bash
git add -A src eslint.config.js tests/e2e/deterministic/forced-colors.spec.ts ../docs/architecture/18_FRONTEND_ARCHITECTURE.md
git commit -m "a11y: focus stays visible in forced colours (W1)"
```

### Task 3: One `<main>`, one `<h1>`, no skipped levels (W2)

**Files:**
- Create: `svelte/eslint-rules/main-landmark-in-shell-only.js`
- Modify: `svelte/eslint-rules/index.js`, `svelte/eslint.config.js` (enable in the Task 2 block)
- Modify: `svelte/src/lib/components/project/ProjectSelector.svelte:273` and its closing tag (`<main` → `<div`)
- Modify: `svelte/src/routes/projects/[project_id]/analysis/+page.svelte` (sr-only `<h1>`)
- Modify: `svelte/src/lib/components/layers/LayerPanel.svelte:66`, `svelte/src/lib/components/analysis/panels/DownloadPanel.svelte:82` (`<h3>` → `<h2>`, same classes)
- Modify: `svelte/src/routes/preferences/[section]/+page.svelte` (sr-only `<h1>{group.label}</h1>`)
- Modify: `svelte/messages/en.json` (add `analysis_page_heading`)
- Modify: `svelte/tests/e2e/deterministic/fixtures.ts` (second axe pass)
- Modify: `docs/architecture/18_FRONTEND_ARCHITECTURE.md`
- Test: `svelte/scripts/main-landmark-in-shell-only.test.mjs`

**Interfaces:**
- Produces: rule `ghsci/main-landmark-in-shell-only`, messageId `main`, message `"Only the shell layouts render <main>; use a <div> or <section>."`. Allowed files: paths ending `src/routes/+layout.svelte` and `src/routes/(auth)/+layout.svelte` (compare with `context.filename`, normalised to `/`).
- Produces: `STRUCTURE_RULES = ['landmark-no-duplicate-main', 'landmark-one-main', 'page-has-heading-one', 'heading-order', 'landmark-unique']` in `fixtures.ts`; `audit()` returns WCAG and structure violations together.

- [ ] **Step 1: Write the failing rule test**: valid — `<main>` with `filename: '/x/src/routes/+layout.svelte'` and `'/x/src/routes/(auth)/+layout.svelte'`; `<div>` anywhere. Invalid — `<main>` with `filename: '/x/src/lib/components/project/ProjectSelector.svelte'`, error `main`.

- [ ] **Step 2: Run it to verify it fails**

Run: `node --test scripts/main-landmark-in-shell-only.test.mjs`
Expected: FAIL, module not found.

- [ ] **Step 3: Implement the rule** (visitor on `SvelteElement` whose `name.name === 'main'`), register it in `index.js`, enable it as `'error'`.

- [ ] **Step 4: Add the structure pass to `audit()`** in `fixtures.ts`: run `new AxeBuilder({ page }).withRules(STRUCTURE_RULES).analyze()` after the WCAG pass and concatenate its `violations`. Rename the assertion labels from `'WCAG 2.2 A/AA violations'` to `'WCAG 2.2 A/AA and page-structure violations'` (both call sites).

- [ ] **Step 5: Run the full deterministic suite to see what fails**

Run: `npx playwright test tests/e2e/deterministic`
Expected: FAIL on at least `page-has-heading-one` (Analysis, Preferences), `landmark-no-duplicate-main` (projects list), `heading-order`.

- [ ] **Step 6: Fix the markup**
  - `ProjectSelector.svelte`: `<main …>` → `<div …>`, same classes.
  - Analysis page: first child of the page's root `div`: `<h1 class="sr-only">{m.analysis_page_heading()}</h1>`; add `"analysis_page_heading": "Analysis"` to `en.json`.
  - `LayerPanel` and `DownloadPanel` group headings: `<h3>` → `<h2>`.
  - Preferences section page: `<h1 class="sr-only">{group.label}</h1>` before the `{#await}`.
  - Any further `heading-order` / landmark report from Step 5: fix by changing heading level or landmark element only (no visual change); list each file in the commit message body.

- [ ] **Step 7: Run the gates**

Run: `npm run i18n -- --sort && npm run i18n && npm run lint && npm run check && npx playwright test tests/e2e/deterministic`
Expected: PASS.

- [ ] **Step 8: Document** in § Accessibility, extending the existing landmark bullet: "One `<h1>` per view (visually hidden where the design has no title) and no skipped heading levels. `ghsci/main-landmark-in-shell-only` keeps `<main>` in the shell layouts; every e2e journey also runs axe's page-structure rules (`STRUCTURE_RULES` in `tests/e2e/deterministic/fixtures.ts`)."

- [ ] **Step 9: Commit**

```bash
git add -A eslint-rules scripts src messages tests ../docs/architecture/18_FRONTEND_ARCHITECTURE.md eslint.config.js
git commit -m "a11y: one main landmark, one h1 per view, axe structure rules (W2)"
```

### Task 4: State that survives forced colours, scannable QR (W3)

**Files:**
- Modify: `svelte/src/lib/components/ui/status-pill/conditionClasses.ts` (`DOT` table)
- Modify: `svelte/src/lib/components/ui/segmented-progress/segmented-progress.svelte` (`TONE` table and track `div`)
- Modify: `svelte/src/lib/components/project/home/ProjectStateBlock.svelte:151` (add `data-slot="status-dot"`)
- Modify: `svelte/src/app.css` (selected-state rule, inside the Task 2 forced-colours block)
- Modify: `svelte/src/routes/(auth)/login/+page.svelte:201` (QR `<svg>`)
- Modify: `docs/architecture/18_FRONTEND_ARCHITECTURE.md`
- Test: `svelte/src/routes/(auth)/login/login-enrollment.svelte.test.ts` (add test)
- Test: `svelte/tests/e2e/deterministic/forced-colors.spec.ts` (add test)

**Interfaces:**
- Consumes: `forced-colors.spec.ts` and its imports (Task 2).

- [ ] **Step 1: Write the failing tests**
  - In `login-enrollment.svelte.test.ts`:

    ```ts
    test('the setup QR keeps its own colours in forced colours', async () => {
      await enroll();
      const qr = document.querySelector('svg[aria-label="Authenticator setup QR code"]')!;
      const style = getComputedStyle(qr);
      expect(style.forcedColorAdjust).toBe('none');
      expect(style.backgroundColor).toBe('rgb(255, 255, 255)');
    });
    ```

  - In `forced-colors.spec.ts`:

    ```ts
    test('status dots and the selected option stay visible in forced colours', async ({ page }) => {
      await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
      await page.emulateMedia({ forcedColors: 'active' });
      await page.goto(`/projects/${FIXTURE_PROJECT_ID}`);
      const canvas = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
      const dot = page.locator('[data-slot="status-dot"]').first();
      expect(await dot.evaluate((e) => getComputedStyle(e).backgroundColor)).not.toBe(canvas);

      await page.goto('/preferences/appearance');
      const bg = (l: Locator) => l.evaluate((e) => getComputedStyle(e).backgroundColor);
      expect(await bg(page.getByRole('radio', { checked: true }).first()))
        .not.toBe(await bg(page.getByRole('radio', { checked: false }).first()));
    });
    ```

- [ ] **Step 2: Run them to verify they fail**

Run: `npx vitest run "src/routes/(auth)/login/login-enrollment.svelte.test.ts" && npx playwright test tests/e2e/deterministic/forced-colors.spec.ts`
Expected: FAIL — `forcedColorAdjust` is `auto`; dot and radios equal the canvas colour.

- [ ] **Step 3: Implement**
  - QR `<svg>`: add class `forced-color-adjust-none`.
  - `DOT`: append `forced-colors:bg-[CanvasText]` to `ok`, `busy`, `attention`, `error`; `forced-colors:bg-[GrayText]` to `none`.
  - `segmented-progress`: every `TONE` value gains `forced-colors:bg-[Highlight]` (`muted`: `forced-colors:bg-[GrayText]`); the track `div` gains `forced-colors:border forced-colors:border-[CanvasText]`.
  - `ProjectStateBlock` dot span: `data-slot="status-dot"`.
  - `app.css`, inside the unlayered forced-colours block:

    ```css
    :where([aria-checked='true'], [aria-selected='true'], [aria-pressed='true'],
           [aria-current='page'], [aria-current='true'], [data-selected]):not(
    	[role='checkbox'], [role='switch'], input) {
    	background-color: Highlight;
    	color: HighlightText;
    }
    ```

- [ ] **Step 4: Run the tests and gates**

Run: `npx vitest run "src/routes/(auth)/login/login-enrollment.svelte.test.ts" src/lib/components/ui && npx playwright test tests/e2e/deterministic/forced-colors.spec.ts && npm run lint && npm run check`
Expected: PASS. If the selected-option assertion still fails, Chromium is forcing the author's system colour: change the rule to `outline: 2px solid Highlight; outline-offset: -2px;` and assert on `outlineStyle` instead (record which in the commit body).

- [ ] **Step 5: Document** in § Accessibility: "In forced colours, state never rests on a background alone: status dots and progress segments map to system colours in their shared class tables, selected options get `Highlight` from one rule in `app.css`, and the MFA QR code opts out (`forced-color-adjust: none`) because its colours are the information."

- [ ] **Step 6: Commit**

```bash
git add -A src tests ../docs/architecture/18_FRONTEND_ARCHITECTURE.md
git commit -m "a11y: status, selection and QR survive forced colours (W3)"
```

### Task 5: Font sizes follow the user's setting (W4)

**Files:**
- Create: `svelte/eslint-rules/no-px-font-size.js`
- Modify: `svelte/eslint-rules/index.js`, `svelte/eslint.config.js` (enable in the Task 2 block)
- Modify: `svelte/src/app.css` (`@theme` token)
- Modify: the 21 files with `text-[<n>px]` (list: `grep -rlE "text-\[[0-9.]+px\]" src`)
- Modify: `docs/architecture/18_FRONTEND_ARCHITECTURE.md`
- Test: `svelte/scripts/no-px-font-size.test.mjs`, `svelte/scripts/css-guards.test.mjs` (create), `svelte/src/lib/a11y/text-scale.svelte.test.ts` (create)

**Interfaces:**
- Consumes: `classTokenVisitors`, `utilityOf` (Task 1).
- Produces: rule `ghsci/no-px-font-size`, messageId `px`, message `"Font sizes are rem so they follow the user's setting: use text-2xs/text-xs/… or text-[<n>rem]."`. Flags utilities matching `/^text-\[\d+(\.\d+)?px\]$/` and, in a Svelte `<style>` element's text, `/font-size:\s*\d+(\.\d+)?px/`.
- Produces: Tailwind token `text-2xs` = `0.6875rem`, line height `calc(1 / 0.6875)`.

- [ ] **Step 1: Write the failing tests**
  - Rule test: valid `class="text-2xs"`, `class="text-[0.8125rem]"`, `class="size-[18px]"`, `<style>p { font-size: 0.75rem }</style>`; invalid `class="text-[11px]"`, `class="md:text-[10.5px]"`, `cn("text-[9px]")`, `<style>p { font-size: 12px }</style>`, all messageId `px`.
  - `css-guards.test.mjs`: reads `src/app.css`, asserts no match for `/font-size:\s*\d+(\.\d+)?px/`, and asserts `--text-2xs: 0.6875rem` is present.
  - `text-scale.svelte.test.ts` (imports `../../app.css`): append `<span class="text-2xs">a</span>` to `document.body`, set `document.documentElement.style.fontSize = '20px'`, expect computed `fontSize` `'13.75px'`; reset the root font size afterwards.

- [ ] **Step 2: Run them to verify they fail**

Run: `node --test scripts/no-px-font-size.test.mjs scripts/css-guards.test.mjs && npx vitest run src/lib/a11y/text-scale.svelte.test.ts`
Expected: FAIL (rule missing, token missing, `text-2xs` unstyled).

- [ ] **Step 3: Implement**
  - `app.css`: add `@theme { --text-2xs: 0.6875rem; --text-2xs--line-height: calc(1 / 0.6875); }`.
  - Rule file + registration + enable as `'error'`.
  - Codemod: `text-[9px]`, `text-[10px]`, `text-[11px]` → `text-2xs`; `text-[13px]` → `text-[0.8125rem]`; `text-[15px]` → `text-[0.9375rem]`.

- [ ] **Step 4: Run tests and gates**

Run: `node --test 'scripts/*.test.mjs' && npx vitest run src/lib/a11y/text-scale.svelte.test.ts && npm run lint && npm run check && npx playwright test tests/e2e/deterministic`
Expected: PASS (e2e confirms no contrast or layout regressions in the journeys).

- [ ] **Step 5: Document** in § Accessibility: "Font sizes are rem, never px (`ghsci/no-px-font-size`, `scripts/css-guards.test.mjs`); the smallest size is `text-2xs` (0.6875rem, 11 px at default)."

- [ ] **Step 6: Commit**

```bash
git add -A eslint-rules scripts src eslint.config.js ../docs/architecture/18_FRONTEND_ARCHITECTURE.md
git commit -m "a11y: rem font sizes with an 11px floor (W4)"
```

### Task 6: Table headers and names (W5), and the statement

**Files:**
- Create: `svelte/eslint-rules/table-semantics.js`
- Modify: `svelte/eslint-rules/index.js`, `svelte/eslint.config.js`
- Modify: `svelte/src/lib/components/admin/InvitationsPanel.svelte:234-242` (`scope="col"` on 6 `<th>`; `aria-label={m.admin_invitations_table_label()}` on `<table>`)
- Modify: `svelte/src/routes/compare/+page.svelte:123` (`aria-label={m.compare_table_label()}`)
- Modify: `svelte/src/lib/components/admin/SortableHeader.svelte` (`<th>` gets `scope="col"`), `svelte/src/lib/components/admin/UsersPanel.svelte:499` (the non-sortable `<th>`: `scope="col"`)
- Modify: `svelte/messages/en.json` (`admin_invitations_table_label`: "Invitations"; `compare_table_label`: "City comparison"; `a11y_method` text)
- Modify: `svelte/src/routes/(auth)/accessibility/+page.svelte` (`PREPARED` → the merge date)
- Modify: `docs/architecture/18_FRONTEND_ARCHITECTURE.md`
- Test: `svelte/scripts/table-semantics.test.mjs`

**Interfaces:**
- Consumes: `ghsci` plugin (Task 1).
- Produces: rule `ghsci/table-semantics`, messageIds `scope` ("Every <th> needs scope=\"col\", \"row\", \"colgroup\" or \"rowgroup\".") and `name` ("Name every <table> with a <caption>, aria-label or aria-labelledby."). A `scope` attribute counts whether static or an expression; a `<table>` passes if it has `aria-label`/`aria-labelledby` (static or expression) or a direct child element `caption`.

- [ ] **Step 1: Write the failing rule test**: valid `<table aria-label="x"><tr><th scope="col">a</th></tr></table>`, `<table><caption>c</caption><tr><th scope={s}>a</th></tr></table>`, `<table aria-labelledby="h"></table>`; invalid `<table><tr><th>a</th></tr></table>` (errors: `name`, `scope`), `<table aria-label="x"><tr><th>a</th></tr></table>` (`scope`). (Test fixtures may use raw text: `no-raw-text` is not under test.)

- [ ] **Step 2: Run it to verify it fails**

Run: `node --test scripts/table-semantics.test.mjs`
Expected: FAIL, module not found.

- [ ] **Step 3: Implement the rule, register and enable it; fix the four files; add the messages.** Update `a11y_method` in `en.json` to: "The method used is a self-assessment. Every journey in the application's browser test suite is checked automatically against WCAG 2.2 levels A and AA and for page structure, one uses the results map with the keyboard alone, and keyboard focus and state are checked with Windows high-contrast colours emulated. A review with the NVDA and VoiceOver screen readers has not yet been done." Set `PREPARED` to the merge date (`YYYY-MM-DD`).

- [ ] **Step 4: Run the gates**

Run: `npm run i18n -- --sort && npm run i18n && node --test 'scripts/*.test.mjs' && npm run lint && npm run check && npx vitest run src/lib/components/admin && npx playwright test tests/e2e/deterministic`
Expected: PASS. (`a11y_method`'s Spanish draft is now stale; plan 2 re-translates every changed key.)

- [ ] **Step 5: Document** in § Accessibility: "Every `<th>` has `scope` and every `<table>` a name — `<caption>`, `aria-label` or `aria-labelledby` (`ghsci/table-semantics`)."

- [ ] **Step 6: Commit**

```bash
git add -A eslint-rules scripts src messages eslint.config.js ../docs/architecture/18_FRONTEND_ARCHITECTURE.md
git commit -m "a11y: table header scope and names; statement method and date (W5)"
```

### Task 7: Whole-branch verification

**Files:** none changed unless a check fails.

- [ ] **Step 1: Run every gate from a clean build**

Run: `npm ci && npm run lint && npm run check && npm run test && node --test 'scripts/*.test.mjs' && npm run build && npx playwright test tests/e2e/deterministic && npx -y modern-web-guidance@latest legacy-scan src --json`
Expected: all PASS; `legacy-scan` reports `"totalFindings": 0`; the bundle budget report shows no route grew by more than 15 KiB.

- [ ] **Step 2: Confirm the findings are closed**

Run: `grep -rnE "(^|[\s\"'\`:])outline-none" src --include=*.svelte --include=*.ts; grep -rnE "text-\[[0-9.]+px\]" src; grep -rn "<main" src --include=*.svelte`
Expected: no `outline-none`, no `text-[Npx]`; `<main` only in `src/routes/+layout.svelte` and `src/routes/(auth)/+layout.svelte`.
