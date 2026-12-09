# Motor Research Dependencies

- Three.js 0.187.0, MIT: https://github.com/mrdoob/three.js/tree/r187
  Core ES modules and the OrbitControls, CSS2DRenderer and Line2 addon dependency
  closure. License: `three/LICENSE.txt`.
- Chart.js 4.6.3, MIT: https://github.com/chartjs/Chart.js/tree/v4.6.3
  Official UMD distribution. License: `Chart-LICENSE.md`.

Packages were downloaded from the official npm registry with their SHA-512
integrity checked. Three.js core modules were minified without bundling using
esbuild 0.27.1 (`--minify --format=esm --target=es2020 --legal-comments=inline`).
Only the research page loads these files. No CDN or runtime build tools are used.
