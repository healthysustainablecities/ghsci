import createClient from 'openapi-fetch';
import type { paths } from './schema';

// Typed GHSCI API client (generated SDK only — see `npm run generate:api`).
//
// The OpenAPI paths already include the `/api/v1/...` prefix, and the browser
// reaches the API on the same origin — proxied to it by this server's
// `hooks.server.ts` in a built run, or the Vite proxy in dev. So the base URL
// is the current origin — no prefix here.
export const api = createClient<paths>({ baseUrl: '' });
