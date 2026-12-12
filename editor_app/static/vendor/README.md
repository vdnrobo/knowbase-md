# Local Editor Assets

The editor serves its assets locally; editing and preview do not require a CDN.

- Frontend bundle: dependencies and exact versions in `editor_app/package-lock.json`.
  Copyright notices and licenses are in `licenses/` and `editor.js.LEGAL.txt`.
- highlight.js 11.9.0: built from `frontend/highlight-entry.js`; BSD-3-Clause.
- MathJax 3.2.2: `mathjax/tex-svg.js` and local support assets; Apache-2.0.
  Upstream: https://github.com/mathjax/MathJax-src/tree/3.2.2
  License: `MathJax-LICENSE`.
- occt-import-js 0.0.23: `occt/`; LGPL-2.1-or-later.
  Upstream and corresponding source: https://github.com/kovacsv/occt-import-js/tree/0.0.23
  Open CASCADE notices: `occt/license.occt.txt`.
  Importer license: `occt/license.occt-import-js.txt`.

Three.js, DOMPurify, marked and the site's quiz/tab scripts are reused from
`static/` and retain their existing notices. Runtime Python dependencies are
listed in `requirements-editor.txt`.

To rebuild the frontend, run `npm ci`, `npm run build` and
`node scripts/collect-licenses.mjs` from `editor_app/`. Node is needed only for
development; the checked-in bundles are sufficient to run the editor.
