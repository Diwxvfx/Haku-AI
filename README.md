# Haku AI frontend

React 19 + TypeScript + Vite + Tailwind CSS 4.

```powershell
npm install
npm run dev
```

The app calls the FastAPI backend at `http://127.0.0.1:8000` by default. Override it with `VITE_API_BASE`:

```powershell
$env:VITE_API_BASE = "http://127.0.0.1:8000"
npm run dev
```

Build and type-check:

```powershell
npm run build
npm run lint
```

See the [root README](../README.md) for backend setup, API keys, storage, and the delete-only retention rule.
