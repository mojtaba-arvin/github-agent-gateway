# GitHub Agent Gateway site

Static marketing site for GitHub Agent Gateway. The design and browser-rendered architecture GIF exporter were migrated from the Netlify export in `commands` and adapted for GitHub Pages.

## Local development

```bash
cd site
pnpm install
pnpm dev
pnpm test
pnpm typecheck
pnpm build
```

The Vite base path is configured for the project Pages URL:
https://mojtaba-arvin.github.io/github-agent-gateway/

This site is static. It does not host or proxy Gateway operations; the operational Gateway remains in the repository's existing Python and GitHub Actions implementation.
