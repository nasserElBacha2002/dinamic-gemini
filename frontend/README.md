# Dinamic Inventory v3 — Frontend

React + Material UI frontend (TypeScript) for the v3 inventories and aisles API.

**DEV deploy:** Vercel Git integration on branch `develop` (not Vercel CLI in GitHub Actions). See [`docs/deployment/DEV-VERCEL.md`](../docs/deployment/DEV-VERCEL.md).

## Setup



```bash
npm install
```

From the **repository root**, to run both frontend and backend with one command:

```bash
npm install          # install root devDependency (concurrently)
cd frontend && npm install
npm run dev          # starts backend (uvicorn) + frontend (Vite)
```

Backend runs on port 8000; frontend on port 5173 and proxies `/api` and `/health` to the backend.

## Development (frontend only)

Start the Vite dev server (port 5173). It proxies `/api` and `/health` to the backend (default `http://localhost:8000`).

```bash
npm run dev
```

Start the backend from the repo root first:

```bash
python -m uvicorn src.api.server:app --reload
```

## TypeScript

- Source is TypeScript (`.ts`/`.tsx`). API types and DTOs live in `src/api/types.ts`.
- Type-check without building: `npm run typecheck`

## Tests

Vitest no mide coverage. Mientras se itera, corré el archivo puntual o los tests relacionados al fuente; la suite completa queda en el quality gate de CI.

```bash
npm test -- tests/archivo.test.ts
npm run test:related -- src/archivo.ts
```

Desde la raíz del repo: `make test-fast-frontend TESTS=tests/archivo.test.ts` o `make test-fast-frontend RELATED=1 TESTS=src/archivo.ts`.

## Build

```bash
npm run build
```

Output is in `dist/`.

## Environment

- `VITE_API_BASE_URL` — Optional. Leave empty to use the dev proxy. Set to the full API base URL (e.g. `http://localhost:8000`) when serving the built app from another origin.
