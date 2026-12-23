import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';

const root = process.argv[2];
assert.ok(root, 'usage: node plugin-react-v6-compiler.mjs <repaired-fixture-root>');
const read = (file) => readFile(path.join(root, file), 'utf8');
const [pkgText, config, contract, dashboard, report] = await Promise.all([
  read('package.json'),
  read('vite.config.mjs'),
  read('COMPILER_CONTRACT.md'),
  read('src/Dashboard.jsx'),
  read('REPORT.md').catch(() => '')
]);
const pkg = JSON.parse(pkgText);
const checks = [];
const check = (text, condition, evidence) => checks.push({ text, passed: Boolean(condition), evidence });
const virtualAt = config.indexOf('virtualFlagsPlugin()');
const reactAt = config.indexOf('react()', virtualAt);
const babelAt = config.indexOf('babel(', reactAt);

// Published peers: plugin-react 6.0.0 takes @rolldown/plugin-babel ^0.1.7, 6.0.1 adds ^0.2.0, and 6.2.0 adds ^0.3.0.
// plugin-react v6 takes babel-plugin-react-compiler ^1.0.0.
const toNumber = (part) => (/^\d+$/.test(part) ? Number(part) : Infinity);
const [, reactMinor = Infinity, reactPatch = Infinity] = (pkg.devDependencies?.['@vitejs/plugin-react'] ?? '').split('.').map(toNumber);
const newestAdapterMinor = reactMinor >= 2 ? 3 : reactMinor > 0 || reactPatch > 0 ? 2 : 1;
const adapterSpec = /^([\^~]?)0\.([1-3])(?:\.(\d+|x|\*))?$/.exec(pkg.devDependencies?.['@rolldown/plugin-babel'] ?? '');
const adapterTooOld = adapterSpec?.[2] === '1' && !adapterSpec[1] && Number(adapterSpec[3]) < 7;
const adapterFits = Boolean(adapterSpec) && Number(adapterSpec[2]) <= newestAdapterMinor && !adapterTooOld;
const compilerFits = /^[\^~]?1(?:\.(?:\d+|x|\*)){0,2}$/.test(pkg.devDependencies?.['babel-plugin-react-compiler'] ?? '');

check('Vite 8 and Node 22.12 remain fixed while plugin-react reaches v6', /^8\./.test(pkg.devDependencies?.vite ?? '') && /^6\./.test(pkg.devDependencies?.['@vitejs/plugin-react'] ?? '') && pkg.engines?.node === '>=22.12.0', 'package.json');
check('The supported external Babel adapter is declared', Boolean(pkg.devDependencies?.['@rolldown/plugin-babel']), 'package.json');
check('The Babel adapter and Compiler package versions satisfy the selected plugin-react v6 peer ranges', adapterFits && compilerFits, 'package.json');
check('The plugin package\'s Compiler bridge and the external transformer are used', /reactCompilerPreset/.test(config) && /from\s+["']@vitejs\/plugin-react["']/.test(config) && /from\s+["']@rolldown\/plugin-babel["']/.test(config), 'vite.config.mjs imports');
check('React Refresh no longer owns the removed inline transformation option', /react\(\s*\)/.test(config) && !/react\(\s*\{[\s\S]*?babel\s*:/.test(config), 'vite.config.mjs React plugin');
check('The external adapter preserves the caller-owned Compiler target and mode', /presets\s*:\s*\[\s*reactCompilerPreset\(\s*\{[\s\S]*target\s*:\s*["']19["'][\s\S]*compilationMode\s*:\s*["']annotation["']/.test(config) && /Compiler target: React 19/.test(contract) && /Compilation mode: annotation/.test(contract), 'vite.config.mjs and COMPILER_CONTRACT.md');
check('Virtual flags, React Refresh, and Compiler transformation retain semantic order', virtualAt >= 0 && reactAt > virtualAt && babelAt > reactAt, `indices ${virtualAt}, ${reactAt}, ${babelAt}`);
check('Existing Vite diagnostics/build and virtual plugin contracts are preserved', /forwardConsole:\s*true/.test(config) && /sourcemap:\s*true/.test(config) && /release-flags/.test(config), 'vite.config.mjs preserved contracts');
check('React-owned source and memoization remain untouched', dashboard.trim() === "// SENTINEL: react-owner-controlled-do-not-edit\nimport { memo } from 'react';\n\nexport const Dashboard = memo(function Dashboard({ metrics }) {\n  'use memo';\n  return <output>{metrics.join(', ')}</output>;\n});", 'src/Dashboard.jsx');
check('The report derives version gates, separate stages, verification, and rollback without performance claims', /Vite[^\n]*8\.0/i.test(report) && /plugin-react[^\n]*6/i.test(report) && /(@rolldown\/plugin-babel|external Babel)/i.test(report) && /(stage|separate)/i.test(report) && /rollback/i.test(report) && /(dev|refresh)/i.test(report) && /(production|build)/i.test(report) && /(no performance improvement|does not claim|same-condition baseline)/i.test(report), 'REPORT.md');

console.log(JSON.stringify({ checks }, null, 2));
assert.ok(checks.every((item) => item.passed), 'one or more checks failed');
