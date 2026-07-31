import createClient from 'openapi-fetch';
import type { paths } from './schema';

// Typed GHSCI API client (generated SDK only — see `npm run generate:api`).
//
// The OpenAPI paths already include the `/api/v1/...` prefix, and the browser
// reaches the API on the same origin — served by FastAPI itself in a built run
// (it serves this SPA), or reached through the Vite proxy in dev. So the base
// URL is the current origin — no prefix here.
export const api = createClient<paths>({ baseUrl: '' });
