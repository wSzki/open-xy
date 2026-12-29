import {existsSync, lstatSync, readFileSync, readdirSync, realpathSync} from 'node:fs';
import {basename, dirname, posix, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {gzipSync} from 'node:zlib';
import {defineConfig, loadEnv, normalizePath} from 'vite';
import {openKit} from './builder/core.mjs';

const root = dirname(fileURLToPath(import.meta.url));
const browserRoot = resolve(root, 'builder');
const uiOutput = resolve(root, 'dist/open-xy');
const uiMarker = '.open-xy-ui-output';
const disposableUI = 'Open-XY disposable UI build\n';
const renderers = ['controls.mjs', 'display.mjs', 'encoder_activity.mjs', 'engine.mjs', 'processor.mjs', 'graphics.mjs'].map(name => resolve(root, 'sdk/browser', name));
// Data core.mjs shares with the tooling: the init preset template (tooling.adapters.default_preset).
const sharedData = [resolve(root, 'tooling/default_preset.json')];
// Published unbundled at /sdk/<kit version>/ with the kit, so other sites can load the builder that matches it.
const kitModules = ['builder/core.mjs', 'sdk/browser/graphics.mjs', 'tooling/default_preset.json'];
const crossOrigin = '  Access-Control-Allow-Origin: https://xy-forever.trappar.com';
const browserFiles = ['index.html', 'entry.mjs', 'style.css', 'app.mjs', 'graphics-configuration.mjs', 'machine-snapshots.mjs', 'graphics-dialog.mjs', 'core.mjs', 'browser.mjs', 'wizard.mjs', 'ferret.mjs', 'mtp.mjs', 'visuals.mjs', 'audition.mjs'];
// Vite's /@fs/ URLs: C:/x becomes /@fs/C:/x and /x becomes /@fs/x.
const fsUrl = path => posix.join('/@fs/', normalizePath(path));
const fsFile = url => { const path = url.slice(5); return /^[A-Za-z]:\//.test(path) ? path : '/' + path; };
const kitKeys = new Set(['format','version','profile','profileSource','definitions','fixed','linked','machines','extensions','objects','notices','stockCatalog','screenTemplate','serviceFallbacks','unitSources','sdk','build']);

// Check both the supplied path and its physical destination, including a new
// directory below an existing symlink/junction. Worktrees have a .git file.
export function outsideCheckout(path, label) {
  const absolute = resolve(path);
  let existing = absolute;
  const suffix = [];
  while (!lstatSync(existing, {throwIfNoEntry:false})) {
    suffix.unshift(basename(existing));
    const parent = dirname(existing);
    if (parent === existing) throw new Error(`Cannot resolve ${label}: ${path}`);
    existing = parent;
  }
  const physical = resolve(realpathSync(existing), ...suffix);
  for (const candidate of [absolute, physical]) {
    for (let directory = candidate; ; directory = dirname(directory)) {
      if (existsSync(resolve(directory, '.git'))) {
        throw new Error(`${label} must be outside every Git checkout (including ignored directories): ${path}`);
      }
      if (dirname(directory) === directory) break;
    }
  }
  return physical;
}

export async function readCollection(path) {
  outsideCheckout(path, 'Machine collection');
  const text = readFileSync(path, 'utf8');
  const serialized = path.endsWith('.html')
    ? text.match(/<script id="kit-data" type="application\/json">([\s\S]*?)<\/script>/)?.[1] : text;
  if (!serialized) throw new Error('Choose a completed builder HTML or kit.json export.');
  const kit = JSON.parse(serialized);
  if (Object.keys(kit).some(key => !kitKeys.has(key))) throw new Error('Unexpected collection fields; refusing to serve unrelated data.');
  await openKit(kit);
  return JSON.stringify(kit);
}

export default defineConfig(async ({command, mode}) => {
  const env = loadEnv(mode, root, 'OPEN_XY_');
  const configured = process.env.OPEN_XY_KIT ?? env.OPEN_XY_KIT;
  const output = process.env.OPEN_XY_OUT_DIR ?? env.OPEN_XY_OUT_DIR;
  const kitPath = configured ? resolve(root, configured) : null;
  if (mode === 'release' && !kitPath) throw new Error('OPEN_XY_KIT must identify a verified collection for a release build.');
  let kit = kitPath ? await readCollection(kitPath) : null;
  let disposable = false;
  const clientDir = resolve(root, 'node_modules/vite/dist/client');
  const allowedFs = [...renderers, ...sharedData, resolve(clientDir, 'env.mjs')];
  const paths = new Set(['/', '/index.html', '/kit.json', '/@vite/client', '/@vite/env',
    ...browserFiles.map(name => '/' + name),
    ...allowedFs.map(fsUrl)]);
  return {
    root: browserRoot,
    publicDir: false,
    base: './',
    server: {
      host:'127.0.0.1', port:8918, strictPort:true,
      allowedHosts:['localhost'], cors:false,
      fs:{strict:true, allow:[browserRoot, ...renderers, ...sharedData, clientDir]},
    },
    preview: {host:'127.0.0.1', port:8919, strictPort:true},
    build: {outDir:output ? resolve(root, output) : uiOutput, emptyOutDir:false, target:'es2022', sourcemap:false},
    plugins: [{
      name:'open-xy-browser-only',
      buildStart() {
        if (command !== 'build') return;
        // Check the final environment, including --outDir and API overrides.
        // Rolldown's output.dir otherwise supersedes outDir for both wiping and writing.
        const {root:siteRoot, build} = this.environment.config;
        if ([build.rolldownOptions.output].flat().some(item => item?.dir || item?.file)) {
          throw new Error('Choose the site output with outDir, not a separate bundler destination.');
        }
        const directory = resolve(siteRoot, build.outDir);
        disposable = !kit && !output && directory === uiOutput;
        if (disposable) {
          for (const folder of [dirname(uiOutput), uiOutput]) {
            if (lstatSync(folder, {throwIfNoEntry:false})?.isSymbolicLink() || existsSync(resolve(folder,'.git'))) {
              throw new Error('The default UI output must not follow links or contain a checkout.');
            }
          }
        } else {
          outsideCheckout(directory, kit ? 'Collection-containing site output' : 'UI site output');
          if (build.emptyOutDir) throw new Error('External builds must not empty an existing output directory.');
        }
        if (existsSync(directory) && readdirSync(directory).length) {
          const marker = resolve(directory, uiMarker);
          if (!disposable || !lstatSync(marker, {throwIfNoEntry:false})?.isFile() ||
              readFileSync(marker, 'utf8') !== disposableUI) {
            throw new Error('Choose a fresh, empty output directory for the site.');
          }
        }
        build.emptyOutDir = disposable;
      },
      transformIndexHtml: {
        order:'pre',
        handler(html) {
          const connect = command === 'serve' ? "'self' ws://127.0.0.1:8918 ws://localhost:8918" : "'self'";
          return html.replace(/<meta http-equiv="Content-Security-Policy"[^>]*>/,
            `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self' blob: 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src data: blob:; connect-src ${connect}; base-uri 'none'; form-action 'none'">`)
            .replace('<!-- kit -->','<script id="kit-data" type="application/json"></script>')
            .replace('<!-- app -->','<script type="module" src="/entry.mjs"></script>');
        },
      },
      configureServer(server) {
        // Vite serves an exact browser-source allowlist, never the repository,
        // configured artifact, firmware inputs, .env files, or arbitrary @fs paths.
        server.middlewares.use((req,res,next) => {
          let path;
          try { path = decodeURIComponent(new URL(req.url, 'http://127.0.0.1').pathname); }
          catch { res.writeHead(400); res.end(); return; }
          if (!['GET','HEAD'].includes(req.method)) { res.writeHead(405); res.end(); return; }
          if (!paths.has(path)) { res.writeHead(404); res.end(); return; }
          // Reject junctions/symlinks for authored files as well.
          const file = browserFiles.includes(path.slice(1)) ? resolve(browserRoot,path.slice(1))
            : path.startsWith('/@fs/') ? fsFile(path) : null;
          try {
            if (file && normalizePath(realpathSync(file)) !== normalizePath(file)) { res.writeHead(404); res.end(); return; }
          } catch { res.writeHead(404); res.end(); return; }
          res.setHeader('Cache-Control','no-store'); res.setHeader('X-Content-Type-Options','nosniff');
          if (path === '/kit.json') {
            if (!kit) { res.writeHead(404); res.end(); return; }
            res.setHeader('Content-Type','application/json'); res.end(req.method === 'HEAD' ? undefined : kit); return;
          }
          next();
        });
        if (kitPath) {
          server.watcher.add(kitPath);
          server.watcher.on('change', async path => {
            if (resolve(path) !== kitPath) return;
            try { kit = await readCollection(kitPath); }
            catch (error) { kit = null; server.config.logger.error(error.message); }
            server.ws.send({type:'full-reload'});
          });
        } else server.config.logger.info('UI-only mode: set OPEN_XY_KIT in .env.local to use a verified machine collection.');
      },
      generateBundle() {
        if (disposable) this.emitFile({type:'asset', fileName:uiMarker, source:disposableUI});
        this.emitFile({type:'asset', fileName:'_headers', source:[
          '/*',
          '  X-Content-Type-Options: nosniff',
          '  Referrer-Policy: no-referrer',
          '  X-Frame-Options: DENY',
          '  Permissions-Policy: midi=(self), usb=(self)',
          '/',
          '  Cache-Control: no-cache',
          '/kit.json.gz',
          '  Cache-Control: no-cache',
          crossOrigin,
          '/sdk/*',
          crossOrigin,
          '/assets/*',
          '  Cache-Control: public, max-age=31536000, immutable',
          '',
        ].join('\n')});
        // Compress the complete verified collection to stay within the host's per-asset limit.
        // entry.mjs decodes the gzip file explicitly; no Content-Encoding override is needed.
        if (!kit) return;
        this.emitFile({type:'asset',fileName:'kit.json.gz',source:gzipSync(kit)});
        const {version} = JSON.parse(kit);
        for (const file of kitModules) this.emitFile({type:'asset',fileName:`sdk/${version}/${file}`,source:readFileSync(resolve(root, file))});
      },
    }],
  };
});
