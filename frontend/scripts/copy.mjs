import { copyFileSync, mkdirSync } from 'node:fs';
const root = new URL('../', import.meta.url);
const dist = new URL('../dist/', import.meta.url);
mkdirSync(new URL('assets/docs/', dist), { recursive: true });
for (const file of ['swagger-ui-bundle.js', 'swagger-ui-bundle.js.LICENSE.txt', 'swagger-ui.css', 'LICENSE', 'NOTICE']) {
  copyFileSync(new URL('../node_modules/swagger-ui-dist/' + file, import.meta.url), new URL('assets/docs/' + file, dist));
}
for (const file of ['redoc.standalone.js', 'redoc.standalone.js.LICENSE.txt']) {
  copyFileSync(new URL('../node_modules/redoc/bundles/' + file, import.meta.url), new URL('assets/docs/' + file, dist));
}
copyFileSync(new URL('../node_modules/redoc/LICENSE', import.meta.url), new URL('assets/docs/redoc-LICENSE', dist));
mkdirSync(new URL('brand/', dist), { recursive: true });
copyFileSync(new URL('index.html', root), new URL('index.html', dist));
copyFileSync(new URL('src/styles.css', root), new URL('assets/styles.css', dist));
copyFileSync(new URL('src/manifest.webmanifest', root), new URL('manifest.webmanifest', dist));
for (const name of ['mosaivue-logo.png', 'mosaivue-icon.png', 'mosaivue-stacked.png']) {
  copyFileSync(new URL(`src/brand/${name}`, root), new URL(`brand/${name}`, dist));
}
