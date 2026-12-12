import { readdir, readFile, mkdir, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = fileURLToPath(new URL('../', import.meta.url));
const target = path.join(root, 'static/vendor/licenses');
await mkdir(target, { recursive: true });
const report = [];
async function collect(directory) {
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    if (!entry.isDirectory() || entry.name.startsWith('.')) continue;
    const folder = path.join(directory, entry.name);
    if (entry.name.startsWith('@')) { await collect(folder); continue; }
    let pkg;
    try { pkg = JSON.parse(await readFile(path.join(folder, 'package.json'), 'utf8')); }
    catch { continue; }
    const names = (await readdir(folder)).filter(name => /^(licen[cs]e|copying|notice)([.-]|$)/i.test(name));
    const files = [];
    for (const name of names) {
      const content = await readFile(path.join(folder, name), 'utf8').catch(() => null);
      if (content === null) continue;
      const filename = pkg.name.replaceAll('/', '__') + '__' + name;
      await writeFile(path.join(target, filename), content);
      files.push(filename);
    }
    report.push({ name: pkg.name, version: pkg.version, license: pkg.license || '', homepage: pkg.homepage || '', files });
  }
}
await collect(path.join(root, 'node_modules'));
report.sort((a, b) => a.name.localeCompare(b.name));
await writeFile(path.join(target, 'manifest.json'), JSON.stringify(report, null, 2) + '\n');
console.log(`Collected licenses for ${report.length} frontend packages.`);
