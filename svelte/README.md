# sv

Everything you need to build a Svelte project, powered by [`sv`](https://github.com/sveltejs/cli).

## Creating a project

If you're seeing this, you've probably already done this step. Congrats!

```sh
# create a new project in the current directory
npx sv create

# create a new project in my-app
npx sv create my-app
```

## Developing

Once you've created a project and installed dependencies with `npm install` (or `pnpm install` or `yarn`), start a development server:

```sh
npm run dev

# or start the server and open the app in a new browser tab
npm run dev -- --open
```

## Building

To create a production version of your app:

```sh
npm run build
```

You can preview the production build with `npm run preview`.

> To deploy your app, you may need to install an [adapter](https://svelte.dev/docs/kit/adapters) for your target environment.

## User-facing strings (i18n)

Paraglide is wired in (`project.inlang/`, `messages/en.json`, compiled to
`$lib/paraglide` by Vite and by `npm run check`). Adoption is incremental,
with one rule:

**Any user-facing string in a file you touch becomes a paraglide message.**

- Add the key to `messages/en.json` (snake_case, prefixed by surface, e.g.
  `error_page_reload`, `tour_next`); `{placeholders}` for interpolation.
- Use it via `import * as m from '$lib/paraglide/messages';` →
  `m.error_page_reload()`.
- Not user-facing (leave alone): `data-*`/test ids, `aria-*` values that
  mirror an adjacent visible message, log/console text, API enum values.
- The only locale is `en` until a second one lands; do not machine-translate.

Converted so far: onboarding (welcome, checklist, tours, help menu), the
route error page, and the render-failure boundaries.
